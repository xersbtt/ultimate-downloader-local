"""
Ultimate Downloader Local - GUI Application
CustomTkinter-based GUI mirroring the Colab ipywidgets interface.
"""
import customtkinter as ctk
import threading
import queue
import os
import sys
import io
from pathlib import Path
from typing import Optional, Callable, List, Dict, Any
import tkinter as tk
from tkinter import messagebox, filedialog

from ud_local.config import (
    DOWNLOAD_BASE, CONFIG_DIR, get_token,
    MAX_CONCURRENT_DEFAULT, DEFAULT_SUBTITLE_LANGS, AVAILABLE_SUBTITLE_LANGS,
    DEFAULT_SETTINGS
)
from ud_local.models import (
    DownloadTask, load_session, save_session, clear_session, session_exists, get_history,
    load_settings, save_settings, get_setting, set_setting, SEQUENTIAL_LINK_TYPES, task_from_dict
)
from ud_local.config import TMDB_CLEARED
from ud_local.cancellation import stop_active_downloads
from ud_local.resolvers import get_gofile_session, resolve_all_links
from ud_local.downloaders import run_parallel_downloads
from ud_local.pipeline import run_download_pipeline
from ud_local.tmdb import (
    analyze_batch_metadata, apply_tmdb_overrides, tmdb_is_enabled,
    resolve_tmdb_override, set_tmdb_match, get_tmdb_match,
)
from ud_local.utils import analyze_batch_episodes


class QueueWriter(io.TextIOBase):
    """
    A file-like object that redirects writes to a message queue.
    Used to capture terminal output and mirror it to the GUI log.
    """
    def __init__(self, message_queue: queue.Queue, original_stream=None):
        super().__init__()
        self.message_queue = message_queue
        self.original_stream = original_stream
        self.buffer = ""
    
    def write(self, text: str) -> int:
        if not text:
            return 0
        
        # Also write to original stream (terminal) if available
        if self.original_stream:
            try:
                self.original_stream.write(text)
                self.original_stream.flush()
            except Exception:
                pass
        
        # Buffer partial lines (without newline)
        self.buffer += text
        
        # Process complete lines
        while '\n' in self.buffer:
            line, self.buffer = self.buffer.split('\n', 1)
            # Clean up Rich formatting codes for GUI display
            clean_line = self._strip_ansi(line.strip())
            if clean_line:
                try:
                    self.message_queue.put({"type": "log", "text": clean_line})
                except Exception:
                    pass
        
        return len(text)
    
    def _strip_ansi(self, text: str) -> str:
        """Remove ANSI escape codes from text."""
        import re
        ansi_pattern = re.compile(r'\x1b\[[0-9;]*m|\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?\x07')
        return ansi_pattern.sub('', text)
    
    def flush(self):
        # Flush any remaining buffered content
        if self.buffer.strip():
            clean_line = self._strip_ansi(self.buffer.strip())
            if clean_line:
                try:
                    self.message_queue.put({"type": "log", "text": clean_line})
                except Exception:
                    pass
            self.buffer = ""
        if self.original_stream:
            try:
                self.original_stream.flush()
            except Exception:
                pass
    
    def isatty(self) -> bool:
        return False
    
    def readable(self) -> bool:
        return False
    
    def writable(self) -> bool:
        return True

# Set appearance
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Path to .env file
ENV_FILE = Path(__file__).parent / ".env"


def save_token_to_env(key: str, value: str):
    """Save or update a token in the .env file."""
    if not value.strip():
        return  # Don't save empty values
    
    lines = []
    found = False
    
    # Read existing .env
    if ENV_FILE.exists():
        with open(ENV_FILE, 'r') as f:
            lines = f.readlines()
    
    # Update or add the key
    new_lines = []
    for line in lines:
        if line.strip().startswith(f"{key}="):
            new_lines.append(f"{key}={value}\n")
            found = True
        else:
            new_lines.append(line)
    
    if not found:
        new_lines.append(f"{key}={value}\n")
    
    # Write back
    with open(ENV_FILE, 'w') as f:
        f.writelines(new_lines)


class DownloaderApp(ctk.CTk):
    """Main GUI Application."""
    
    def __init__(self):
        super().__init__()
        
        self.title("Ultimate Downloader Local v3.1.0")
        self.geometry("900x850")
        self.minsize(700, 600)
        
        # State
        self.queue_items: List[DownloadTask] = []
        self.is_downloading = False
        self.message_queue = queue.Queue()
        
        # Load persistent settings
        self._settings = load_settings()
        
        # Save original stdout/stderr for restoration
        self._original_stdout = sys.stdout
        self._original_stderr = sys.stderr
        
        # Set up stdout/stderr redirection to capture terminal output
        self._setup_output_redirection()
        
        # Build UI
        self._create_widgets()
        self._layout_widgets()
        self._check_resume()
        
        # Start message polling
        self.after(100, self._poll_messages)
        
        # Clean up on close
        self.protocol("WM_DELETE_WINDOW", self._on_close)
    
    def _setup_output_redirection(self):
        """Redirect stdout/stderr to capture terminal output in GUI log."""
        # Create queue writers that also pass through to original streams
        self._queue_stdout = QueueWriter(self.message_queue, self._original_stdout)
        self._queue_stderr = QueueWriter(self.message_queue, self._original_stderr)
        
        # Redirect sys.stdout and sys.stderr
        sys.stdout = self._queue_stdout
        sys.stderr = self._queue_stderr
        
        # Reconfigure Rich consoles in all modules to use our redirected stdout
        try:
            from rich.console import Console
            gui_console = Console(file=self._queue_stdout, force_terminal=False, no_color=True)
            
            # Reconfigure downloaders module
            from ud_local import downloaders
            downloaders.console = gui_console
            
            # Reconfigure processors module  
            from ud_local import processors
            processors.console = gui_console
        except Exception:
            # If we can't reconfigure, basic print() will still work
            pass
    
    def _on_close(self):
        """Clean up and restore stdout/stderr on window close."""
        # Restore original stdout/stderr
        sys.stdout = self._original_stdout
        sys.stderr = self._original_stderr
        self.destroy()
    
    def _create_widgets(self):
        """Create all UI widgets."""
        
        # === HEADER ===
        self.header_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.title_label = ctk.CTkLabel(
            self.header_frame, 
            text="🚀 Ultimate Downloader Local",
            font=ctk.CTkFont(size=24, weight="bold")
        )
        self.version_label = ctk.CTkLabel(
            self.header_frame,
            text=f"v3.1.0 | Download: {DOWNLOAD_BASE}",
            font=ctk.CTkFont(size=12),
            text_color="gray"
        )
        
        # === SETTINGS PANEL (create frame early so token widgets can be attached) ===
        self.settings_frame = ctk.CTkFrame(self)
        self.settings_title = ctk.CTkLabel(self.settings_frame, text="⚙️ Settings", font=ctk.CTkFont(weight="bold"))
        
        # === TOKEN INPUTS (in Settings panel) ===
        self.gofile_label = ctk.CTkLabel(self.settings_frame, text="Gofile Token:")
        self.gofile_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="Optional")
        self.gofile_entry.insert(0, get_token("GOFILE_TOKEN"))
        self.gofile_entry.bind("<FocusOut>", lambda e: self._save_tokens())
        
        self.rd_label = ctk.CTkLabel(self.settings_frame, text="RD Token:")
        self.rd_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="Real-Debrid API Key")
        self.rd_entry.insert(0, get_token("RD_TOKEN"))
        self.rd_entry.bind("<FocusOut>", lambda e: self._save_tokens())

        # Debrid service selector (None / Real-Debrid / TorBox)
        self.debrid_label = ctk.CTkLabel(self.settings_frame, text="Debrid:")
        self.debrid_var = ctk.StringVar(value=self._settings.get("debrid_service", "None"))
        self.debrid_dropdown = ctk.CTkComboBox(
            self.settings_frame, values=["None", "Real-Debrid", "TorBox"],
            variable=self.debrid_var, width=140, state="readonly",
            command=lambda v: self._on_debrid_change(v)
        )

        self.tb_label = ctk.CTkLabel(self.settings_frame, text="TB Token:")
        self.tb_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="TorBox API Key")
        self.tb_entry.insert(0, get_token("TB_TOKEN"))
        self.tb_entry.bind("<FocusOut>", lambda e: self._save_tokens())

        self.fshare_email_label = ctk.CTkLabel(self.settings_frame, text="FShare Email:")
        self.fshare_email_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="FShare VIP email")
        self.fshare_email_entry.insert(0, get_token("FSHARE_EMAIL"))
        self.fshare_email_entry.bind("<FocusOut>", lambda e: self._save_tokens())

        self.fshare_pass_label = ctk.CTkLabel(self.settings_frame, text="FShare Password:")
        self.fshare_pass_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="FShare VIP password", show="*")
        self.fshare_pass_entry.insert(0, get_token("FSHARE_PASSWORD"))
        self.fshare_pass_entry.bind("<FocusOut>", lambda e: self._save_tokens())

        self.tmdb_label = ctk.CTkLabel(self.settings_frame, text="TMDB Key:")
        self.tmdb_entry = ctk.CTkEntry(self.settings_frame, width=300, placeholder_text="TMDB API key (optional metadata matching)")
        self.tmdb_entry.insert(0, get_token("TMDB_API_KEY"))
        self.tmdb_entry.bind("<FocusOut>", lambda e: self._save_tokens())
        self.tmdb_enabled_var = ctk.BooleanVar(value=self._settings.get("tmdb_enabled", True))
        self.tmdb_check = ctk.CTkCheckBox(
            self.settings_frame, text="TMDB matching",
            variable=self.tmdb_enabled_var, command=self._on_tmdb_toggle
        )

        # === OPTIONS ROW ===
        self.options_frame = ctk.CTkFrame(self)
        
        self.showname_label = ctk.CTkLabel(self.options_frame, text="Show Name:")
        self.showname_entry = ctk.CTkEntry(self.options_frame, width=150, placeholder_text="Optional override")
        
        self.playlist_label = ctk.CTkLabel(self.options_frame, text="Playlist:")
        self.playlist_entry = ctk.CTkEntry(self.options_frame, width=100, placeholder_text="1,3,5-10")

        self.year_label = ctk.CTkLabel(self.options_frame, text="Year:")
        self.year_entry = ctk.CTkEntry(self.options_frame, width=70, placeholder_text="e.g. 2025")
        self.year_entry.insert(0, self._settings.get("year", ""))
        self.year_entry.bind("<FocusOut>", lambda e: self._on_year_change())

        self.retry_label = ctk.CTkLabel(self.options_frame, text="Auto Retry:")
        self.retry_entry = ctk.CTkEntry(self.options_frame, width=50, placeholder_text="off")
        self.retry_entry.insert(0, self._settings.get("auto_retry", ""))
        self.retry_entry.bind("<FocusOut>", lambda e: self._on_retry_change())

        self.parallel_label = ctk.CTkLabel(self.options_frame, text="Parallel:")
        self.parallel_slider = ctk.CTkSlider(self.options_frame, from_=1, to=5, number_of_steps=4, width=100)
        self.parallel_slider.set(MAX_CONCURRENT_DEFAULT)
        self.parallel_value = ctk.CTkLabel(self.options_frame, text=str(MAX_CONCURRENT_DEFAULT), width=20)
        self.parallel_slider.configure(command=self._update_parallel_label)
        
        # === OPTIONS ROW 2 (Category & Media Type) ===
        self.options2_frame = ctk.CTkFrame(self)
        
        # Category Override dropdown
        self.category_label = ctk.CTkLabel(self.options2_frame, text="Category:")
        self.category_var = ctk.StringVar(value=self._settings.get("category_override", "Auto"))
        self.category_dropdown = ctk.CTkComboBox(
            self.options2_frame, values=["Auto", "Movie", "Series"],
            variable=self.category_var, width=100, state="readonly",
            command=self._on_category_change
        )
        
        # Media Type toggle
        self.media_label = ctk.CTkLabel(self.options2_frame, text="Media:")
        self.media_var = ctk.StringVar(value=self._settings.get("media_type", "Movies/TV"))
        self.media_toggle = ctk.CTkSegmentedButton(
            self.options2_frame, values=["Movies/TV", "Anime"],
            variable=self.media_var, width=160,
            command=self._on_media_type_change
        )
        
        # Auto-organize checkbox
        self.organize_var = ctk.BooleanVar(value=self._settings.get("auto_organize", True))
        self.organize_check = ctk.CTkCheckBox(
            self.options2_frame, text="Auto-Organize",
            variable=self.organize_var, command=self._on_organize_change
        )
        
        # === LINKS INPUT ===
        self.links_frame = ctk.CTkFrame(self)
        self.links_label = ctk.CTkLabel(self.links_frame, text="📋 Paste Links:")
        self.links_text = ctk.CTkTextbox(self.links_frame, height=120)
        self.links_text.insert("0.0", "")
        
        # Right-click context menu for links textbox
        self.context_menu = tk.Menu(self, tearoff=0)
        self.context_menu.add_command(label="Cut", command=lambda: self._context_cut())
        self.context_menu.add_command(label="Copy", command=lambda: self._context_copy())
        self.context_menu.add_command(label="Paste", command=lambda: self._context_paste())
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Select All", command=lambda: self._context_select_all())
        self.links_text.bind("<Button-3>", self._show_context_menu)
        
        # Right-click context menu for entry widgets
        self.entry_context_menu = tk.Menu(self, tearoff=0)
        self.entry_context_menu.add_command(label="Cut", command=self._entry_cut)
        self.entry_context_menu.add_command(label="Copy", command=self._entry_copy)
        self.entry_context_menu.add_command(label="Paste", command=self._entry_paste)
        self.entry_context_menu.add_separator()
        self.entry_context_menu.add_command(label="Select All", command=self._entry_select_all)
        
        # Track the currently focused entry for context menu operations
        self._active_entry = None
        
        # Bind context menu to all entry widgets
        for entry in [
            self.gofile_entry, self.rd_entry, self.tb_entry,
            self.fshare_email_entry, self.fshare_pass_entry,
            self.showname_entry, self.playlist_entry, self.year_entry
        ]:
            entry.bind("<Button-3>", self._show_entry_context_menu)
        
        # === ACTION BUTTONS ROW (inside links frame) ===
        self.links_buttons_frame = ctk.CTkFrame(self.links_frame, fg_color="transparent")
        
        # Resolve button
        self.resolve_btn = ctk.CTkButton(
            self.links_buttons_frame, text="🔍 Resolve Links",
            command=self._resolve_links, width=130
        )
        
        # Quick Download button (resolve & download immediately)
        self.quick_download_btn = ctk.CTkButton(
            self.links_buttons_frame, text="⚡ Quick Download",
            command=self._on_quick_download, fg_color="#28a745", hover_color="#218838", width=140
        )
        
        # Resume button
        self.resume_btn = ctk.CTkButton(
            self.links_buttons_frame, text="🔄 Resume",
            command=self._on_resume, fg_color="orange", hover_color="darkorange", width=100
        )
        
        # Stop button (enabled only while a batch is running)
        self.stop_btn = ctk.CTkButton(
            self.links_buttons_frame, text="🛑 Stop", width=80,
            fg_color="#b02a37", hover_color="#8b2130",
            command=self._on_stop, state="disabled"
        )

        # Settings button
        self.settings_btn = ctk.CTkButton(
            self.links_buttons_frame, text="⚙️", width=40,
            command=self._toggle_settings
        )
        
        # History button
        self.history_btn = ctk.CTkButton(
            self.links_buttons_frame, text="📜", width=40,
            command=self._show_history
        )
        
        # === QUEUE PREVIEW ===
        self.queue_frame = ctk.CTkFrame(self)
        self.queue_header = ctk.CTkLabel(self.queue_frame, text="📋 Queue Preview", font=ctk.CTkFont(weight="bold"))
        
        # Queue listbox with scrollbar
        self.queue_listbox_frame = ctk.CTkFrame(self.queue_frame)
        self.queue_listbox = tk.Listbox(
            self.queue_listbox_frame, 
            selectmode=tk.EXTENDED,
            height=6,
            bg="#2b2b2b", fg="white", 
            selectbackground="#1f538d",
            font=("Consolas", 10)
        )
        self.queue_scrollbar = ctk.CTkScrollbar(self.queue_listbox_frame, command=self.queue_listbox.yview)
        self.queue_listbox.configure(yscrollcommand=self.queue_scrollbar.set)
        
        # Queue controls - Start button here (after resolving)
        self.queue_controls = ctk.CTkFrame(self.queue_frame, fg_color="transparent")
        self.queue_start_btn = ctk.CTkButton(
            self.queue_controls, text="▶ Start Download", 
            command=self._on_start, fg_color="green", hover_color="darkgreen", width=130
        )
        self.subs_btn = ctk.CTkButton(
            self.queue_controls, text="📄 Subs Only",
            command=self._on_subs_only, width=100
        )
        self.queue_up_btn = ctk.CTkButton(self.queue_controls, text="▲", width=40, command=self._queue_up)
        self.queue_down_btn = ctk.CTkButton(self.queue_controls, text="▼", width=40, command=self._queue_down)
        self.queue_select_all_btn = ctk.CTkButton(self.queue_controls, text="Select All", width=80, command=self._queue_select_all)
        self.queue_remove_btn = ctk.CTkButton(self.queue_controls, text="Remove", width=70, fg_color="red", hover_color="darkred", command=self._queue_remove)
        self.queue_clear_btn = ctk.CTkButton(self.queue_controls, text="Clear", width=60, command=self._queue_clear)
        self._queue_sort_reverse = False
        self.queue_sort_btn = ctk.CTkButton(self.queue_controls, text="Sort A-Z", width=80, command=self._queue_sort)

        # Fix Match row (manual TMDB correction for selected queue rows)
        self.fixmatch_frame = ctk.CTkFrame(self.queue_frame, fg_color="transparent")
        self.fixmatch_label = ctk.CTkLabel(self.fixmatch_frame, text="🎬 Fix Match:")
        self.fixmatch_entry = ctk.CTkEntry(
            self.fixmatch_frame, width=320,
            placeholder_text="TMDB URL, tv:12345 / movie:12345, or title to search"
        )
        self.fixmatch_apply_btn = ctk.CTkButton(self.fixmatch_frame, text="Match Selected", width=110, command=self._apply_fix_match)
        self.fixmatch_clear_btn = ctk.CTkButton(self.fixmatch_frame, text="Clear Match", width=95, command=self._clear_fix_match)
        
        # === PROGRESS (Text-based) ===
        self.progress_frame = ctk.CTkFrame(self)
        
        # Main progress text - large and prominent
        self.progress_main = ctk.CTkLabel(
            self.progress_frame, 
            text="Ready", 
            font=ctk.CTkFont(size=16, weight="bold")
        )
        
        # Details: file progress with percentage and speed
        self.progress_file = ctk.CTkLabel(
            self.progress_frame, 
            text="", 
            font=ctk.CTkFont(size=13),
            text_color="#00ff88"  # Bright green
        )
        
        # Batch progress and ETA
        self.progress_batch = ctk.CTkLabel(
            self.progress_frame, 
            text="", 
            font=ctk.CTkFont(size=11),
            text_color="gray"
        )
        
        # === LOG OUTPUT (collapsible, hidden by default) ===
        self.log_frame = ctk.CTkFrame(self)
        self.log_toggle_btn = ctk.CTkButton(
            self, text="📝 Show Log", width=100,
            command=self._toggle_log
        )
        self.log_header = ctk.CTkLabel(self.log_frame, text="📝 Log Output", font=ctk.CTkFont(weight="bold"))
        self.log_text = ctk.CTkTextbox(self.log_frame, height=150, state="disabled")
        self.log_visible = False
        
        # === SETTINGS PANEL ADDITIONAL WIDGETS ===
        
        self.clear_history_btn = ctk.CTkButton(
            self.settings_frame, text="Clear History", width=120,
            command=lambda: self._clear_file("history")
        )
        self.clear_session_btn = ctk.CTkButton(
            self.settings_frame, text="Clear Session", width=120,
            fg_color="orange", command=lambda: self._clear_file("session")
        )
        self.clear_ytarchive_btn = ctk.CTkButton(
            self.settings_frame, text="Clear YT Archive", width=120,
            command=lambda: self._clear_file("ytarchive")
        )
        self.settings_close_btn = ctk.CTkButton(
            self.settings_frame, text="Close", width=80,
            command=self._toggle_settings
        )
        
        # Directory settings
        self.settings_dirs_label = ctk.CTkLabel(self.settings_frame, text="📁 Download Directories:", font=ctk.CTkFont(weight="bold"))
        
        self.settings_tv_label = ctk.CTkLabel(self.settings_frame, text="TV Shows:")
        self.settings_tv_entry = ctk.CTkEntry(self.settings_frame, width=250, placeholder_text="TV Shows")
        self.settings_tv_entry.insert(0, os.getenv("UD_TV_PATH", "TV Shows"))
        self.settings_tv_browse = ctk.CTkButton(
            self.settings_frame, text="📁", width=35,
            command=lambda: self._browse_directory(self.settings_tv_entry)
        )
        
        self.settings_movie_label = ctk.CTkLabel(self.settings_frame, text="Movies:")
        self.settings_movie_entry = ctk.CTkEntry(self.settings_frame, width=250, placeholder_text="Movies")
        self.settings_movie_entry.insert(0, os.getenv("UD_MOVIE_PATH", "Movies"))
        self.settings_movie_browse = ctk.CTkButton(
            self.settings_frame, text="📁", width=35,
            command=lambda: self._browse_directory(self.settings_movie_entry)
        )
        
        self.settings_misc_label = ctk.CTkLabel(self.settings_frame, text="YouTube/Misc:")
        self.settings_misc_entry = ctk.CTkEntry(self.settings_frame, width=250, placeholder_text="YouTube")
        self.settings_misc_entry.insert(0, os.getenv("UD_YOUTUBE_PATH", "YouTube"))
        self.settings_misc_browse = ctk.CTkButton(
            self.settings_frame, text="📁", width=35,
            command=lambda: self._browse_directory(self.settings_misc_entry)
        )
        
        self.settings_save_btn = ctk.CTkButton(
            self.settings_frame, text="💾 Save Paths", width=100,
            fg_color="green", hover_color="darkgreen",
            command=self._save_directory_settings
        )
        
        self.settings_visible = False
    
    def _layout_widgets(self):
        """Layout all widgets using grid."""
        
        # Header
        self.header_frame.pack(fill="x", padx=20, pady=(15, 5))
        self.title_label.pack(side="left")
        self.version_label.pack(side="right")
        
        # Options (Show Name, Playlist, Parallel)
        self.options_frame.pack(fill="x", padx=20, pady=5)
        self.showname_label.pack(side="left", padx=(10, 5))
        self.showname_entry.pack(side="left", padx=5)
        self.playlist_label.pack(side="left", padx=(20, 5))
        self.playlist_entry.pack(side="left", padx=5)
        self.year_label.pack(side="left", padx=(20, 5))
        self.year_entry.pack(side="left", padx=5)
        self.retry_label.pack(side="left", padx=(20, 5))
        self.retry_entry.pack(side="left", padx=5)
        self.parallel_label.pack(side="left", padx=(20, 5))
        self.parallel_slider.pack(side="left", padx=5)
        self.parallel_value.pack(side="left")
        
        # Options Row 2 (Category, Media Type, Auto-organize)
        self.options2_frame.pack(fill="x", padx=20, pady=5)
        self.category_label.pack(side="left", padx=(10, 5))
        self.category_dropdown.pack(side="left", padx=5)
        self.media_label.pack(side="left", padx=(20, 5))
        self.media_toggle.pack(side="left", padx=5)
        self.organize_check.pack(side="left", padx=20)
        
        # Links
        self.links_frame.pack(fill="x", padx=20, pady=5)
        self.links_label.pack(anchor="w", padx=10)
        self.links_text.pack(fill="x", padx=10, pady=5)
        
        # Buttons row: Resolve, Quick Download, Resume on left; History, Settings on right
        self.links_buttons_frame.pack(fill="x", padx=10, pady=(0, 5))
        self.resolve_btn.pack(side="left", padx=(0, 5))
        self.quick_download_btn.pack(side="left", padx=5)
        self.resume_btn.pack(side="left", padx=5)
        self.stop_btn.pack(side="left", padx=5)
        self.settings_btn.pack(side="right", padx=5)
        self.history_btn.pack(side="right", padx=5)
        
        # Queue
        self.queue_frame.pack(fill="both", expand=True, padx=20, pady=5)
        self.queue_header.pack(anchor="w", padx=10, pady=5)
        self.queue_listbox_frame.pack(fill="both", expand=True, padx=10, pady=5)
        self.queue_listbox.pack(side="left", fill="both", expand=True)
        self.queue_scrollbar.pack(side="right", fill="y")
        
        # Queue controls with Subs Only button
        self.queue_controls.pack(fill="x", padx=10, pady=5)
        self.queue_start_btn.pack(side="left", padx=2)
        self.subs_btn.pack(side="left", padx=2)
        self.queue_up_btn.pack(side="left", padx=2)
        self.queue_down_btn.pack(side="left", padx=2)
        self.queue_select_all_btn.pack(side="left", padx=2)
        self.queue_remove_btn.pack(side="left", padx=2)
        self.queue_clear_btn.pack(side="left", padx=2)
        self.queue_sort_btn.pack(side="left", padx=2)

        # Fix Match row (below queue controls)
        self.fixmatch_frame.pack(fill="x", padx=10, pady=(0, 5))
        self.fixmatch_label.pack(side="left", padx=(0, 5))
        self.fixmatch_entry.pack(side="left", padx=5)
        self.fixmatch_apply_btn.pack(side="left", padx=5)
        self.fixmatch_clear_btn.pack(side="left", padx=5)
        
        # Progress
        self.progress_frame.pack(fill="x", padx=20, pady=10)
        self.progress_main.pack(anchor="w", padx=10, pady=(5, 0))
        self.progress_file.pack(anchor="w", padx=10)
        self.progress_batch.pack(anchor="w", padx=10, pady=(0, 5))
        
        # Log toggle button (log hidden by default)
        self.log_toggle_btn.pack(anchor="w", padx=20, pady=10)
        # Log content layout (not packed until toggled)
        self.log_header.pack(anchor="w", padx=10, pady=5)
        self.log_text.pack(fill="both", expand=True, padx=10, pady=5)
    
    def _update_parallel_label(self, value):
        """Update parallel slider label."""
        self.parallel_value.configure(text=str(int(value)))
    
    def _check_resume(self):
        """Check if resume is available."""
        if session_exists():
            self.resume_btn.configure(state="normal")
            self._log("📂 Previous session found - Resume available")
        else:
            self.resume_btn.configure(state="disabled")
    
    def _on_category_change(self, value):
        """Handle category override change."""
        self._settings["category_override"] = value
        save_settings(self._settings)
        self._log(f"📁 Category override: {value}")
    
    def _on_media_type_change(self, value):
        """Handle media type toggle change."""
        self._settings["media_type"] = value
        save_settings(self._settings)
        self._log(f"🎬 Media type: {value}")
    
    def _on_organize_change(self):
        """Handle auto-organize checkbox change."""
        value = self.organize_var.get()
        self._settings["auto_organize"] = value
        save_settings(self._settings)
        self._log(f"📂 Auto-organize: {'On' if value else 'Off'}")

    def _on_debrid_change(self, value):
        """Handle debrid service selector change."""
        self._settings["debrid_service"] = value
        save_settings(self._settings)
        self._log(f"🔓 Debrid service: {value}")

    def _on_year_change(self):
        """Handle year field change."""
        value = self.year_entry.get().strip()
        self._settings["year"] = value
        save_settings(self._settings)

    def _on_retry_change(self):
        """Handle Auto Retry field change."""
        value = self.retry_entry.get().strip()
        self._settings["auto_retry"] = value
        save_settings(self._settings)

    def _on_tmdb_toggle(self):
        """Handle TMDB matching checkbox change."""
        value = self.tmdb_enabled_var.get()
        self._settings["tmdb_enabled"] = value
        save_settings(self._settings)
        self._log(f"TMDB matching: {'On' if value else 'Off'}")

    def _on_stop(self):
        """Stop the running batch: signal cancellation and kill active downloads."""
        if not self.is_downloading:
            return
        self._log("Stopping batch - terminating active downloads...")
        stop_active_downloads()
        self.stop_btn.configure(state="disabled")

    def _get_auto_retry(self) -> int:
        try:
            return max(0, int(self.retry_entry.get().strip()))
        except ValueError:
            return 0

    def _run_tmdb_matching(self, tasks):
        """Match resolved filenames against TMDB and re-apply manual overrides."""
        if not tmdb_is_enabled():
            return
        filenames = [t.filename for t in tasks if t.filename]
        matched = analyze_batch_metadata(
            filenames,
            show_name_override=self.showname_entry.get(),
            category_override=self.category_var.get()
        )
        apply_tmdb_overrides(tasks)
        if matched:
            self.message_queue.put({"type": "log", "text": f"TMDB: matched {matched} of {len(filenames)} file(s)"})

    def _apply_fix_match(self):
        """Match Selected: resolve the Fix-Match input and apply it to selected queue rows."""
        if not tmdb_is_enabled():
            messagebox.showinfo("TMDB", "Enable TMDB matching (Settings) and set an API key first")
            return
        text = self.fixmatch_entry.get().strip()
        if not text:
            messagebox.showinfo("TMDB", "Enter a TMDB URL, tv:12345 / movie:12345, or a title to search")
            return
        indices = [i for i in self.queue_listbox.curselection() if 0 <= i < len(self.queue_items)]
        if not indices:
            messagebox.showinfo("TMDB", "Select the queue item(s) to correct first")
            return
        match = resolve_tmdb_override(text)
        if not match:
            self._log(f"No TMDB result for '{text}'")
            return
        for i in indices:
            task = self.queue_items[i]
            task.tmdb_override = match
            if task.filename:
                set_tmdb_match(task.filename, match)
        self.fixmatch_entry.delete(0, tk.END)
        self._update_queue_display()
        label = match['name'] + (f" ({match['year']})" if match['year'] else "")
        self._log(f"Matched {len(indices)} item(s) -> {label}")

    def _clear_fix_match(self):
        """Clear Match: drop the TMDB match for selected rows (use filename parsing)."""
        indices = [i for i in self.queue_listbox.curselection() if 0 <= i < len(self.queue_items)]
        if not indices:
            messagebox.showinfo("TMDB", "Select the queue item(s) to clear first")
            return
        for i in indices:
            task = self.queue_items[i]
            task.tmdb_override = TMDB_CLEARED
            if task.filename:
                set_tmdb_match(task.filename, None)
        self._update_queue_display()
        self._log(f"Cleared TMDB match for {len(indices)} item(s) - will use filename parsing")

    def _on_quick_download(self):
        """Quick download: resolve and start immediately."""
        links_text = self.links_text.get("0.0", "end").strip()
        if not links_text:
            messagebox.showwarning("No Links", "Please paste some links first")
            return

        self._log("⚡ Quick Download: Resolving and starting immediately...")

        # Resolve in background then auto-start
        def quick_resolve():
            try:
                urls = [line.strip() for line in links_text.split("\n") if line.strip()]
                gofile_token = self.gofile_entry.get()
                rd_key = self.rd_entry.get()
                tb_key = self.tb_entry.get()
                fshare_email = self.fshare_email_entry.get()
                fshare_password = self.fshare_pass_entry.get()
                debrid_service = self._get_debrid_service()

                session, tokens = get_gofile_session(gofile_token)
                parallel_tasks, youtube_urls, mega_urls, debrid_urls = resolve_all_links(
                    urls, session, tokens, rd_key, tb_key, debrid_service, fshare_email, fshare_password
                )

                # Apply batch episode detection for better naming
                filenames = [t.filename for t in parallel_tasks]
                if len(filenames) >= 2:
                    analyze_batch_episodes(filenames)
                    self.message_queue.put({"type": "log", "text": f"🔍 Batch episode analysis applied to {len(filenames)} files"})
                self._run_tmdb_matching(parallel_tasks)

                # Build queue
                self.queue_items = parallel_tasks.copy()
                for url in youtube_urls:
                    self.queue_items.append(DownloadTask(url=url, filename="YouTube Video", source="youtube", link_type="youtube"))
                for url in mega_urls:
                    self.queue_items.append(DownloadTask(url=url, filename="Mega File", source="mega", link_type="mega"))
                for url in debrid_urls:
                    link_type = "magnet" if url.startswith("magnet:") else ("tb" if debrid_service == "tb" else "rd")
                    self.queue_items.append(DownloadTask(url=url, filename="Debrid Link", source="debrid", link_type=link_type))

                self.message_queue.put({"type": "queue_update"})
                self.message_queue.put({"type": "log", "text": f"✅ Resolved {len(self.queue_items)} items - Starting download..."})

                # Schedule start on main thread
                self.after(100, lambda: self._start_download("video"))

            except Exception as e:
                self.message_queue.put({"type": "log", "text": f"❌ Quick download error: {e}"})

        threading.Thread(target=quick_resolve, daemon=True).start()

    def _save_tokens(self):
        """Save tokens to .env file."""
        gofile = self.gofile_entry.get().strip()
        rd = self.rd_entry.get().strip()
        tb = self.tb_entry.get().strip()
        fshare_email = self.fshare_email_entry.get().strip()
        fshare_password = self.fshare_pass_entry.get().strip()

        if gofile:
            save_token_to_env("GOFILE_TOKEN", gofile)
        if rd:
            save_token_to_env("RD_TOKEN", rd)
        if tb:
            save_token_to_env("TB_TOKEN", tb)
        if fshare_email:
            save_token_to_env("FSHARE_EMAIL", fshare_email)
        if fshare_password:
            save_token_to_env("FSHARE_PASSWORD", fshare_password)
        tmdb = self.tmdb_entry.get().strip()
        if tmdb:
            save_token_to_env("TMDB_API_KEY", tmdb)
    
    def _show_context_menu(self, event):
        """Show right-click context menu."""
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()
    
    def _context_cut(self):
        """Cut selected text."""
        try:
            # Get selected text
            sel = self.links_text.tag_ranges("sel")
            if sel:
                text = self.links_text.get(sel[0], sel[1])
                self.clipboard_clear()
                self.clipboard_append(text)
                self.links_text.delete(sel[0], sel[1])
        except Exception:
            pass
    
    def _context_copy(self):
        """Copy selected text."""
        try:
            sel = self.links_text.tag_ranges("sel")
            if sel:
                text = self.links_text.get(sel[0], sel[1])
                self.clipboard_clear()
                self.clipboard_append(text)
        except Exception:
            pass
    
    def _context_paste(self):
        """Paste from clipboard."""
        try:
            text = self.clipboard_get()
            # Delete selected text first if any
            try:
                sel = self.links_text.tag_ranges("sel")
                if sel:
                    self.links_text.delete(sel[0], sel[1])
            except Exception:
                pass
            # Insert at cursor
            self.links_text.insert("insert", text)
        except Exception:
            pass
    
    def _context_select_all(self):
        """Select all text."""
        self.links_text.tag_add("sel", "1.0", "end-1c")
    
    def _show_entry_context_menu(self, event):
        """Show right-click context menu for entry widgets."""
        # Store reference to the entry that was right-clicked
        self._active_entry = event.widget
        try:
            self.entry_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.entry_context_menu.grab_release()
    
    def _entry_cut(self):
        """Cut selected text from active entry."""
        if not self._active_entry:
            return
        try:
            # CTkEntry wraps a tk Entry, need to access the internal widget
            widget = self._active_entry._entry if hasattr(self._active_entry, '_entry') else self._active_entry
            if widget.selection_present():
                text = widget.selection_get()
                self.clipboard_clear()
                self.clipboard_append(text)
                widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
        except Exception:
            pass
    
    def _entry_copy(self):
        """Copy selected text from active entry."""
        if not self._active_entry:
            return
        try:
            widget = self._active_entry._entry if hasattr(self._active_entry, '_entry') else self._active_entry
            if widget.selection_present():
                text = widget.selection_get()
                self.clipboard_clear()
                self.clipboard_append(text)
        except Exception:
            pass
    
    def _entry_paste(self):
        """Paste from clipboard to active entry."""
        if not self._active_entry:
            return
        try:
            text = self.clipboard_get()
            widget = self._active_entry._entry if hasattr(self._active_entry, '_entry') else self._active_entry
            # Delete selected text first if any
            try:
                if widget.selection_present():
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
            except Exception:
                pass
            # Insert at cursor
            widget.insert(tk.INSERT, text)
        except Exception:
            pass
    
    def _entry_select_all(self):
        """Select all text in active entry."""
        if not self._active_entry:
            return
        try:
            widget = self._active_entry._entry if hasattr(self._active_entry, '_entry') else self._active_entry
            widget.select_range(0, tk.END)
            widget.icursor(tk.END)
        except Exception:
            pass
    
    def _log(self, message: str):
        """Add message to log output."""
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
    
    def _poll_messages(self):
        """Poll message queue for updates from download thread."""
        try:
            while True:
                msg = self.message_queue.get_nowait()
                msg_type = msg.get("type")
                
                if msg_type == "log":
                    self._log(msg["text"])
                elif msg_type == "progress":
                    # Batch progress update
                    label = msg.get("label", "")
                    self.progress_batch.configure(text=label)
                elif msg_type == "file_progress":
                    # Real-time per-file progress
                    filename = msg.get("filename", "")
                    percent = msg.get("percent", 0)
                    speed = msg.get("speed", "")
                    eta = msg.get("eta", "")
                    current = msg.get("current", 0)
                    total = msg.get("total", 0)
                    
                    # Main status
                    self.progress_main.configure(text=f"⬇️ Downloading: {percent}%")
                    
                    # File details with speed
                    file_text = f"📄 {filename}"
                    if speed:
                        file_text += f" @ {speed}"
                    if eta:
                        file_text += f" | ETA: {eta}"
                    self.progress_file.configure(text=file_text)
                    
                    # Batch progress
                    if total > 0:
                        self.progress_batch.configure(text=f"📦 File {current} of {total}")
                    
                    # Force GUI to update
                    self.update()
                elif msg_type == "status":
                    self.progress_main.configure(text=msg["text"])
                elif msg_type == "complete":
                    self._on_download_complete(msg.get("success", True))
                elif msg_type == "queue_update":
                    self._update_queue_display()
        except queue.Empty:
            pass
        
        self.after(100, self._poll_messages)
    
    def _get_debrid_service(self) -> str:
        """Map the Debrid dropdown value to the resolver's service key."""
        return {"Real-Debrid": "rd", "TorBox": "tb"}.get(self.debrid_var.get(), "none")

    def _resolve_links(self):
        """Resolve links from textarea into queue."""
        links_text = self.links_text.get("0.0", "end").strip()
        if not links_text:
            messagebox.showwarning("No Links", "Please paste some links first")
            return

        urls = [line.strip() for line in links_text.split("\n") if line.strip()]
        self._log(f"🔍 Resolving {len(urls)} links...")

        # Get tokens
        gofile_token = self.gofile_entry.get()
        rd_key = self.rd_entry.get()
        tb_key = self.tb_entry.get()
        fshare_email = self.fshare_email_entry.get()
        fshare_password = self.fshare_pass_entry.get()
        debrid_service = self._get_debrid_service()

        # Resolve in background
        def resolve():
            try:
                session, tokens = get_gofile_session(gofile_token)
                parallel_tasks, youtube_urls, mega_urls, debrid_urls = resolve_all_links(
                    urls, session, tokens, rd_key, tb_key, debrid_service, fshare_email, fshare_password
                )

                # Apply batch episode detection for better naming
                filenames = [t.filename for t in parallel_tasks]
                if len(filenames) >= 2:
                    analyze_batch_episodes(filenames)
                    self.message_queue.put({"type": "log", "text": f"🔍 Batch episode analysis applied to {len(filenames)} files"})
                self._run_tmdb_matching(parallel_tasks)

                # Build queue
                self.queue_items = parallel_tasks.copy()
                for url in youtube_urls:
                    self.queue_items.append(DownloadTask(url=url, filename="YouTube Video", source="youtube", link_type="youtube"))
                for url in mega_urls:
                    self.queue_items.append(DownloadTask(url=url, filename="Mega File", source="mega", link_type="mega"))
                for url in debrid_urls:
                    link_type = "magnet" if url.startswith("magnet:") else ("tb" if debrid_service == "tb" else "rd")
                    self.queue_items.append(DownloadTask(url=url, filename="Debrid Link", source="debrid", link_type=link_type))

                self.message_queue.put({"type": "queue_update"})
                self.message_queue.put({"type": "log", "text": f"✅ Resolved {len(self.queue_items)} items"})
            except Exception as e:
                self.message_queue.put({"type": "log", "text": f"❌ Resolve error: {e}"})

        threading.Thread(target=resolve, daemon=True).start()

    def _update_queue_display(self):
        """Update queue listbox from queue_items."""
        self.queue_listbox.delete(0, tk.END)
        icons = {"magnet": "🧲", "magnet_file": "🧲", "tb_magnet_file": "🧲", "fshare": "🇻🇳"}
        for i, task in enumerate(self.queue_items):
            icon = icons.get(task.link_type, "")
            prefix = f"{icon} " if icon else ""
            display = f"{prefix}[{task.source}] {task.filename[:50]}{'...' if len(task.filename) > 50 else ''}"
            # TMDB annotation: matched name/year, manual correction (✎), or cleared (✖)
            if task.tmdb_override == TMDB_CLEARED:
                display += "  ✖ no TMDB"
            elif task.filename:
                match = get_tmdb_match(task.filename)
                if match:
                    mark = " ✎" if task.tmdb_override else ""
                    year = f" ({match['year']})" if match.get('year') else ""
                    display += f"  → {match['name']}{year}{mark}"
            self.queue_listbox.insert(tk.END, display)

    def _queue_sort(self):
        """Sort the queue alphabetically by filename (falls back to URL). Toggles A-Z/Z-A."""
        self.queue_items.sort(
            key=lambda t: (t.filename or t.url).lower(),
            reverse=self._queue_sort_reverse
        )
        self._queue_sort_reverse = not self._queue_sort_reverse
        self.queue_sort_btn.configure(text="Sort Z-A" if self._queue_sort_reverse else "Sort A-Z")
        self._update_queue_display()

    def _queue_up(self):
        """Move selected items up."""
        selected = list(self.queue_listbox.curselection())
        if not selected or selected[0] == 0:
            return
        for i in selected:
            self.queue_items[i], self.queue_items[i-1] = self.queue_items[i-1], self.queue_items[i]
        self._update_queue_display()
        for i in selected:
            self.queue_listbox.select_set(i-1)
    
    def _queue_down(self):
        """Move selected items down."""
        selected = list(self.queue_listbox.curselection())
        if not selected or selected[-1] >= len(self.queue_items) - 1:
            return
        for i in reversed(selected):
            self.queue_items[i], self.queue_items[i+1] = self.queue_items[i+1], self.queue_items[i]
        self._update_queue_display()
        for i in selected:
            self.queue_listbox.select_set(i+1)
    
    def _queue_select_all(self):
        """Select all queue items."""
        self.queue_listbox.select_set(0, tk.END)
    
    def _queue_remove(self):
        """Remove selected items from queue."""
        selected = list(self.queue_listbox.curselection())
        for i in reversed(selected):
            del self.queue_items[i]
        self._update_queue_display()
    
    def _queue_clear(self):
        """Clear entire queue."""
        self.queue_items.clear()
        self._update_queue_display()
    
    def _on_start(self):
        """Start download."""
        if not self.queue_items:
            # Try to resolve first
            self._resolve_links()
            self._log("💡 Click 'Resolve Links' first, then 'Start Download'")
            return
        
        self._start_download("video")
    
    def _on_subs_only(self):
        """Start subs-only download."""
        if not self.queue_items:
            self._resolve_links()
            return
        self._start_download("subs_only")
    
    def _on_resume(self):
        """Resume previous session."""
        if not session_exists():
            messagebox.showinfo("No Session", "No previous session to resume")
            return

        session_data = load_session()
        if session_data:
            all_tasks = [task_from_dict(t) for t in session_data.get("tasks", [])]
            # Include 'downloading' - tasks that were still active when the app closed/crashed
            pending_tasks = [t for t in all_tasks if t.status in ('pending', 'failed', 'downloading')]
            self.queue_items = pending_tasks

            # Restore show name / year / playlist / media type / category from the session
            saved_show_name = session_data.get('show_name_override', '')
            if saved_show_name:
                self.showname_entry.delete(0, tk.END)
                self.showname_entry.insert(0, saved_show_name)
            saved_year = session_data.get('year', '')
            if saved_year:
                self.year_entry.delete(0, tk.END)
                self.year_entry.insert(0, saved_year)
            saved_playlist = session_data.get('playlist_range', '')
            if saved_playlist:
                self.playlist_entry.delete(0, tk.END)
                self.playlist_entry.insert(0, saved_playlist)
            if session_data.get('media_type'):
                self.media_var.set(session_data['media_type'])
            if session_data.get('category_override'):
                self.category_var.set(session_data['category_override'])

            self._update_queue_display()
            self._log(f"📂 Resuming {len(pending_tasks)} of {len(all_tasks)} tasks from session")
            self._start_download("video", all_tasks=all_tasks)
    
    def _start_download(self, mode: str, all_tasks: Optional[List[DownloadTask]] = None):
        """Start download in background thread.

        Args:
            all_tasks: Full task list for session bookkeeping. Defaults to
                self.queue_items. Resume passes the full session task list here
                (including already-'done' tasks) while self.queue_items holds
                only the pending subset shown/editable in the queue.
        """
        if self.is_downloading:
            return

        # Save tokens before starting
        self._save_tokens()

        self.is_downloading = True
        self._set_buttons_enabled(False)
        self.progress_main.configure(text="⏳ Starting download...")
        self.progress_file.configure(text="")
        self.progress_batch.configure(text="")

        # Get settings
        gofile_token = self.gofile_entry.get()
        rd_key = self.rd_entry.get()
        tb_key = self.tb_entry.get()
        fshare_email = self.fshare_email_entry.get()
        fshare_password = self.fshare_pass_entry.get()
        show_name = self.showname_entry.get()
        year = self.year_entry.get()
        playlist = self.playlist_entry.get()
        max_workers = int(self.parallel_slider.get())
        category_override = self.category_var.get()
        media_type = self.media_var.get()
        auto_retry = self._get_auto_retry()

        def download_worker():
            try:
                tasks = self.queue_items
                total = len(tasks)
                current_file = [0]  # Use list for mutable reference in closure

                # Progress callback for real-time updates
                def on_progress(filename, percent, speed, eta=""):
                    # Truncate filename for display
                    display_name = filename[:50] + "..." if len(filename) > 50 else filename
                    current_file[0] += 1 if current_file[0] < total else 0
                    self.message_queue.put({
                        "type": "file_progress",
                        "filename": display_name,
                        "percent": percent,
                        "speed": speed,
                        "eta": eta,
                        "current": current_file[0] or 1,
                        "total": total
                    })

                # Separate by type: everything without a sequential processor goes parallel
                parallel_tasks = [t for t in tasks if t.link_type not in SEQUENTIAL_LINK_TYPES]
                youtube_urls = [t.url for t in tasks if t.link_type == 'youtube']
                mega_urls = [t.url for t in tasks if t.link_type == 'mega']
                debrid_urls = [t.url for t in tasks if t.link_type == 'magnet']
                magnet_file_tasks = [t for t in tasks if t.link_type == 'magnet_file']
                tb_magnet_file_tasks = [t for t in tasks if t.link_type == 'tb_magnet_file']

                # Full session task list for bookkeeping (resume passes the complete
                # session list here; a fresh run's queue_items IS the full list)
                full_task_list = all_tasks if all_tasks is not None else tasks

                total_success, total_failed = run_download_pipeline(
                    all_tasks=full_task_list,
                    parallel_tasks=parallel_tasks,
                    youtube_urls=youtube_urls,
                    mega_urls=mega_urls,
                    debrid_urls=debrid_urls,
                    mode=mode,
                    gofile_token=gofile_token,
                    rd_key=rd_key,
                    tb_key=tb_key,
                    max_workers=max_workers,
                    magnet_file_tasks=magnet_file_tasks,
                    tb_magnet_file_tasks=tb_magnet_file_tasks,
                    show_name=show_name,
                    year=year,
                    playlist_range=playlist,
                    media_type=media_type,
                    category_override=category_override,
                    fshare_email=fshare_email,
                    fshare_password=fshare_password,
                    auto_retry=auto_retry,
                    progress_callback=on_progress
                )

                self.message_queue.put({
                    "type": "progress",
                    "label": f"📦 {total_success} succeeded, {total_failed} failed"
                })
                self.message_queue.put({"type": "complete", "success": total_failed == 0})

            except Exception as e:
                self.message_queue.put({"type": "log", "text": f"❌ Error: {e}"})
                self.message_queue.put({"type": "complete", "success": False})

        threading.Thread(target=download_worker, daemon=True).start()
    
    def _on_download_complete(self, success: bool):
        """Called when download completes."""
        self.is_downloading = False
        self._set_buttons_enabled(True)
        
        if success:
            self.progress_main.configure(text="✅ Complete!")
            self.progress_file.configure(text="All downloads finished successfully")
            self.progress_batch.configure(text="")
            self._log("✅ All downloads completed!")
            clear_session()
            self.queue_items.clear()
            self._update_queue_display()
        else:
            self.progress_main.configure(text="⚠️ Completed with errors")
            self.progress_file.configure(text="Check log for details")
            self._log("⚠️ Completed with some errors - check log above")
        
        self._check_resume()
    
    def _set_buttons_enabled(self, enabled: bool):
        """Enable/disable buttons during download. Stop is the inverse - it is
        only clickable while a batch is running."""
        state = "normal" if enabled else "disabled"
        self.queue_start_btn.configure(state=state)
        self.subs_btn.configure(state=state)
        self.resume_btn.configure(state=state)
        self.resolve_btn.configure(state=state)
        self.quick_download_btn.configure(state=state)
        self.stop_btn.configure(state="disabled" if enabled else "normal")
    
    def _toggle_log(self):
        """Toggle log output panel visibility."""
        if self.log_visible:
            self.log_frame.pack_forget()
            self.log_toggle_btn.configure(text="📝 Show Log")
            self.log_visible = False
            # Shrink window
            self.geometry("900x850")
        else:
            # Pack log after toggle button
            self.log_frame.pack(fill="both", expand=True, padx=20, pady=(5, 15), after=self.log_toggle_btn)
            self.log_toggle_btn.configure(text="📝 Hide Log")
            self.log_visible = True
            # Expand window to show log - taller for 1440p screens
            self.geometry("900x1050")
    
    def _toggle_settings(self):
        """Toggle settings panel visibility."""
        if self.settings_visible:
            self.settings_frame.pack_forget()
            self.settings_visible = False
        else:
            # Pack settings after links frame
            self.settings_frame.pack(fill="x", padx=20, pady=5, after=self.links_frame)
            
            # Title row
            self.settings_title.grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=5)
            
            # API Token settings (at the top)
            self.gofile_label.grid(row=1, column=0, sticky="e", padx=5, pady=3)
            self.gofile_entry.grid(row=1, column=1, columnspan=2, padx=5, pady=3, sticky="w")
            
            self.rd_label.grid(row=2, column=0, sticky="e", padx=5, pady=3)
            self.rd_entry.grid(row=2, column=1, columnspan=2, padx=5, pady=3, sticky="w")

            self.debrid_label.grid(row=3, column=0, sticky="e", padx=5, pady=3)
            self.debrid_dropdown.grid(row=3, column=1, padx=5, pady=3, sticky="w")

            self.tb_label.grid(row=4, column=0, sticky="e", padx=5, pady=3)
            self.tb_entry.grid(row=4, column=1, columnspan=2, padx=5, pady=3, sticky="w")

            self.fshare_email_label.grid(row=5, column=0, sticky="e", padx=5, pady=3)
            self.fshare_email_entry.grid(row=5, column=1, columnspan=2, padx=5, pady=3, sticky="w")

            self.fshare_pass_label.grid(row=6, column=0, sticky="e", padx=5, pady=3)
            self.fshare_pass_entry.grid(row=6, column=1, columnspan=2, padx=5, pady=3, sticky="w")

            self.tmdb_label.grid(row=7, column=0, sticky="e", padx=5, pady=3)
            self.tmdb_entry.grid(row=7, column=1, columnspan=2, padx=5, pady=3, sticky="w")
            self.tmdb_check.grid(row=8, column=1, padx=5, pady=3, sticky="w")

            # Clear buttons row
            self.clear_history_btn.grid(row=9, column=0, padx=5, pady=5)
            self.clear_session_btn.grid(row=9, column=1, padx=5, pady=5)
            self.clear_ytarchive_btn.grid(row=9, column=2, padx=5, pady=5)

            # Directory settings
            self.settings_dirs_label.grid(row=10, column=0, columnspan=4, sticky="w", padx=10, pady=(15, 5))

            self.settings_tv_label.grid(row=11, column=0, sticky="e", padx=5)
            self.settings_tv_entry.grid(row=11, column=1, padx=5, pady=2)
            self.settings_tv_browse.grid(row=11, column=2, padx=2, pady=2)

            self.settings_movie_label.grid(row=12, column=0, sticky="e", padx=5)
            self.settings_movie_entry.grid(row=12, column=1, padx=5, pady=2)
            self.settings_movie_browse.grid(row=12, column=2, padx=2, pady=2)

            self.settings_misc_label.grid(row=13, column=0, sticky="e", padx=5)
            self.settings_misc_entry.grid(row=13, column=1, padx=5, pady=2)
            self.settings_misc_browse.grid(row=13, column=2, padx=2, pady=2)

            self.settings_save_btn.grid(row=14, column=1, sticky="w", padx=5, pady=10)
            self.settings_close_btn.grid(row=14, column=2, sticky="e", padx=5, pady=10)

            self.settings_visible = True
    
    def _clear_file(self, file_type: str):
        """Clear a settings file."""
        from ud_local.config import SESSION_FILE, HISTORY_FILE, YT_ARCHIVE_FILE
        import os
        
        files = {
            "history": HISTORY_FILE,
            "session": SESSION_FILE,
            "ytarchive": YT_ARCHIVE_FILE
        }
        
        filepath = files.get(file_type)
        if filepath and filepath.exists():
            os.remove(filepath)
            self._log(f"🗑️ Cleared {file_type}")
            messagebox.showinfo("Cleared", f"{file_type.title()} cleared successfully")
        else:
            messagebox.showinfo("Not Found", f"{file_type.title()} file not found")
        
        self._check_resume()
    
    def _save_directory_settings(self):
        """Save directory settings to .env file."""
        tv_path = self.settings_tv_entry.get().strip()
        movie_path = self.settings_movie_entry.get().strip()
        misc_path = self.settings_misc_entry.get().strip()
        
        if tv_path:
            save_token_to_env("UD_TV_PATH", tv_path)
        if movie_path:
            save_token_to_env("UD_MOVIE_PATH", movie_path)
        if misc_path:
            save_token_to_env("UD_YOUTUBE_PATH", misc_path)
        
        self._log("💾 Directory settings saved to .env")
        messagebox.showinfo("Saved", "Directory settings saved!\nRestart the app for changes to take effect.")
    
    def _browse_directory(self, entry_widget):
        """Open folder browser and set the selected path to the entry widget."""
        # Start in download base if it exists
        initial_dir = str(DOWNLOAD_BASE) if DOWNLOAD_BASE.exists() else ""
        
        folder = filedialog.askdirectory(
            title="Select Download Directory",
            initialdir=initial_dir
        )
        
        if folder:
            # Clear and set new value
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, folder)
    
    def _show_history(self):
        """Show download history."""
        history = get_history(20)
        if not history:
            messagebox.showinfo("History", "No download history yet")
            return
        
        # Create history window
        history_window = ctk.CTkToplevel(self)
        history_window.title("Download History")
        history_window.geometry("600x400")
        
        history_text = ctk.CTkTextbox(history_window)
        history_text.pack(fill="both", expand=True, padx=10, pady=10)
        
        for entry in history:
            ts = entry.get('timestamp', '')[:16].replace('T', ' ')
            fn = entry.get('filename', 'Unknown')
            src = entry.get('source', '?')
            size = entry.get('size_mb', 0)
            history_text.insert("end", f"[{ts}] {fn}\n  Source: {src}, Size: {size:.1f}MB\n\n")


def main():
    """Launch GUI application."""
    app = DownloaderApp()
    app.mainloop()


if __name__ == "__main__":
    main()

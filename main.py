#!/usr/bin/env python3
"""
SSH & SFTP Manager - Professional Terminal + SFTP
ANSI/VT100 emulation using pyte - full support for tmux, nano, vim, colors
"""

import sys
import os
import paramiko
import pyte
import threading
import subprocess
import tempfile
import json
import zipfile
import shutil
import time
from datetime import datetime
from pathlib import Path
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QLabel, QTextEdit, QTreeWidget, QTreeWidgetItem,
    QMessageBox, QInputDialog, QProgressBar, QFileDialog, QSplitter,
    QGroupBox, QGridLayout, QStatusBar, QMenu, QAction, QDialog,
    QDialogButtonBox, QTabWidget, QCheckBox, QComboBox, QAbstractItemView,
    QProgressDialog, QListWidget, QListWidgetItem
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QFont, QColor

class Settings:
    """Manage application settings"""
    def __init__(self):
        self.settings_file = 'ssh_manager_settings.json'
        self.load_settings()
    
    def load_settings(self):
        """Load settings from JSON file"""
        default_settings = {
            'vscode_path': '',
            'use_custom_vscode': False,
            'auto_upload': True,
            'confirm_upload': True,
            'default_editor': 'ask',  # 'ask', 'vscode', 'builtin', 'download'
            'sync_frequency': 1000,  # milliseconds
            'exclude_patterns': ['.git', '__pycache__', 'node_modules', '.vscode', '*.pyc', '.DS_Store']
        }
        
        try:
            with open(self.settings_file, 'r') as f:
                saved_settings = json.load(f)
                self.settings = {**default_settings, **saved_settings}
        except FileNotFoundError:
            self.settings = default_settings
            self.save_settings()
    
    def save_settings(self):
        """Save settings to JSON file"""
        try:
            with open(self.settings_file, 'w') as f:
                json.dump(self.settings, f, indent=4)
        except Exception as e:
            print(f"Error saving settings: {e}")
    
    def get_vscode_command(self):
        """Get the VS Code executable command"""
        if self.settings['use_custom_vscode'] and self.settings['vscode_path']:
            vscode_path = self.settings['vscode_path']
            if os.path.exists(vscode_path):
                return vscode_path
            else:
                return 'code'  # Fallback to PATH
        return 'code'  # Default to PATH
    
    def get(self, key, default=None):
        return self.settings.get(key, default)
    
    def set(self, key, value):
        self.settings[key] = value
        self.save_settings()

class FolderSyncThread(QThread):
    """Thread for syncing folder changes"""
    status_update = pyqtSignal(str)
    file_synced = pyqtSignal(str)
    sync_complete = pyqtSignal(bool, str)
    
    def __init__(self, ssh_connection, local_folder, remote_path, exclude_patterns=None):
        super().__init__()
        self.ssh = ssh_connection
        self.local_folder = local_folder
        self.remote_path = remote_path
        self.exclude_patterns = exclude_patterns or ['.git', '__pycache__', 'node_modules', '.vscode', '*.pyc', '.DS_Store']
        self.running = True
        self.file_states = {}  # Track file modification times
        
    def should_exclude(self, filepath):
        """Check if file/directory should be excluded"""
        for pattern in self.exclude_patterns:
            if pattern.startswith('*'):
                if filepath.endswith(pattern[1:]):
                    return True
            elif pattern in filepath:
                return True
        return False
    
    def sync_file(self, local_path, remote_path):
        """Sync a single file"""
        try:
            # Create remote directory if it doesn't exist
            remote_dir = os.path.dirname(remote_path)
            try:
                self.ssh.sftp_client.stat(remote_dir)
            except:
                # Create directories recursively
                current_path = ''
                for part in remote_dir.split('/'):
                    if part:
                        current_path += '/' + part
                        try:
                            self.ssh.sftp_client.stat(current_path)
                        except:
                            self.ssh.sftp_client.mkdir(current_path)
            
            # Upload file
            self.ssh.sftp_client.put(local_path, remote_path)
            return True, f"Synced: {os.path.basename(local_path)}"
        except Exception as e:
            return False, f"Failed to sync {local_path}: {str(e)}"
    
    def scan_and_sync(self):
        """Scan local folder and sync changes"""
        changes_made = False
        for root, dirs, files in os.walk(self.local_folder):
            # Filter excluded directories
            dirs[:] = [d for d in dirs if not self.should_exclude(os.path.join(root, d))]
            
            for file in files:
                if not self.running:
                    return False
                
                local_file = os.path.join(root, file)
                if self.should_exclude(local_file):
                    continue
                
                # Calculate relative path
                rel_path = os.path.relpath(local_file, self.local_folder)
                remote_file = os.path.join(self.remote_path, rel_path).replace('\\', '/')
                
                # Check if file needs sync
                current_mtime = os.path.getmtime(local_file)
                if remote_file in self.file_states:
                    if self.file_states[remote_file] == current_mtime:
                        continue  # No change
                
                # Sync the file
                success, msg = self.sync_file(local_file, remote_file)
                if success:
                    self.file_states[remote_file] = current_mtime
                    self.file_synced.emit(msg)
                    changes_made = True
                else:
                    self.status_update.emit(msg)
        
        return changes_made
    
    def run(self):
        """Main sync loop"""
        self.status_update.emit(f"Starting folder sync: {os.path.basename(self.local_folder)}")
        
        # Initial scan and sync
        self.scan_and_sync()
        
        # Continuous monitoring
        while self.running:
            try:
                if self.scan_and_sync():
                    self.sync_complete.emit(True, "Changes synced to server")
                time.sleep(1)  # Check every second
            except Exception as e:
                self.status_update.emit(f"Sync error: {str(e)}")
                time.sleep(2)
        
        self.status_update.emit("Folder sync stopped")
    
    def stop(self):
        """Stop the sync thread"""
        self.running = False

class DownloadThread(QThread):
    """Thread for downloading multiple files"""
    progress = pyqtSignal(int, int)  # current, total
    status = pyqtSignal(str)
    finished = pyqtSignal(bool, str)
    
    def __init__(self, ssh_connection, files, local_dir, zip_mode=False):
        super().__init__()
        self.ssh = ssh_connection
        self.files = files  # List of (remote_path, local_filename)
        self.local_dir = local_dir
        self.zip_mode = zip_mode
        self.zip_path = None
        self._is_cancelled = False
        
    def cancel(self):
        self._is_cancelled = True
        
    def run(self):
        try:
            total = len(self.files)
            if self.zip_mode:
                # Create zip file
                self.zip_path = os.path.join(self.local_dir, f'download_{datetime.now().strftime("%Y%m%d_%H%M%S")}.zip')
                self.status.emit(f"Creating zip file: {os.path.basename(self.zip_path)}")
                
                with zipfile.ZipFile(self.zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                    for idx, (remote_path, local_filename) in enumerate(self.files):
                        if self._is_cancelled:
                            self.finished.emit(False, "Download cancelled by user")
                            return
                            
                        self.status.emit(f"Downloading: {local_filename} ({idx+1}/{total})")
                        
                        # Download to temp file
                        temp_file = tempfile.NamedTemporaryFile(delete=False)
                        temp_file.close()
                        
                        success, msg = self.ssh.download_file(remote_path, temp_file.name)
                        if success:
                            # Add to zip
                            zipf.write(temp_file.name, local_filename)
                            self.progress.emit(idx + 1, total)
                        else:
                            self.status.emit(f"Failed: {local_filename}")
                        
                        # Clean up temp file
                        try:
                            os.unlink(temp_file.name)
                        except:
                            pass
                
                self.finished.emit(True, f"Successfully created: {os.path.basename(self.zip_path)}")
            else:
                # Download files individually
                for idx, (remote_path, local_filename) in enumerate(self.files):
                    if self._is_cancelled:
                        self.finished.emit(False, "Download cancelled by user")
                        return
                        
                    local_path = os.path.join(self.local_dir, local_filename)
                    self.status.emit(f"Downloading: {local_filename} ({idx+1}/{total})")
                    success, msg = self.ssh.download_file(remote_path, local_path)
                    if success:
                        self.progress.emit(idx + 1, total)
                    else:
                        self.status.emit(f"Failed: {local_filename} - {msg}")
                
                self.finished.emit(True, f"Downloaded {total} files to {self.local_dir}")
        except Exception as e:
            self.finished.emit(False, f"Error: {str(e)}")

class SettingsDialog(QDialog):
    """Settings dialog for configuring the application"""
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.init_ui()
        self.load_current_settings()
    
    def init_ui(self):
        self.setWindowTitle('Settings')
        self.setGeometry(300, 300, 650, 550)
        self.setStyleSheet("""
            QDialog {
                background-color: #2d2d2d;
                color: #ffffff;
            }
            QGroupBox {
                color: #ffffff;
                border: 1px solid #3c3c3c;
                margin-top: 10px;
                font-weight: bold;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px 0 5px;
            }
            QLabel {
                color: #ffffff;
            }
            QLineEdit, QTextEdit {
                background-color: #1e1e1e;
                color: #ffffff;
                border: 1px solid #3c3c3c;
                padding: 5px;
            }
            QPushButton {
                background-color: #0e639c;
                color: white;
                border: none;
                padding: 8px 15px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background-color: #1177bb;
            }
            QCheckBox {
                color: #ffffff;
            }
            QComboBox {
                background-color: #1e1e1e;
                color: #ffffff;
                border: 1px solid #3c3c3c;
                padding: 5px;
            }
            QListWidget {
                background-color: #1e1e1e;
                color: #ffffff;
                border: 1px solid #3c3c3c;
            }
        """)
        
        layout = QVBoxLayout()
        
        # Tab widget
        tabs = QTabWidget()
        
        # Editor Settings Tab
        editor_tab = QWidget()
        editor_layout = QVBoxLayout(editor_tab)
        
        # VS Code Settings Group
        vscode_group = QGroupBox("VS Code Configuration")
        vscode_layout = QGridLayout()
        
        self.use_custom_vscode_cb = QCheckBox("Use custom VS Code executable")
        self.use_custom_vscode_cb.toggled.connect(self.on_custom_vscode_toggled)
        
        vscode_layout.addWidget(self.use_custom_vscode_cb, 0, 0, 1, 2)
        
        vscode_layout.addWidget(QLabel("VS Code Path:"), 1, 0)
        self.vscode_path_le = QLineEdit()
        self.vscode_path_le.setPlaceholderText("C:\\Program Files\\Microsoft VS Code\\Code.exe")
        vscode_layout.addWidget(self.vscode_path_le, 1, 1)
        
        btn_browse = QPushButton("Browse...")
        btn_browse.clicked.connect(self.browse_vscode)
        vscode_layout.addWidget(btn_browse, 1, 2)
        
        btn_test = QPushButton("Test VS Code")
        btn_test.clicked.connect(self.test_vscode)
        vscode_layout.addWidget(btn_test, 2, 1, 1, 2)
        
        self.vscode_status = QLabel("")
        self.vscode_status.setStyleSheet("color: #cccccc; font-size: 10px;")
        vscode_layout.addWidget(self.vscode_status, 3, 0, 1, 3)
        
        vscode_group.setLayout(vscode_layout)
        editor_layout.addWidget(vscode_group)
        
        # Default Editor Behavior
        editor_group = QGroupBox("Default Editor Behavior")
        editor_group_layout = QGridLayout()
        
        editor_group_layout.addWidget(QLabel("Default action for programming files:"), 0, 0)
        self.default_editor_cb = QComboBox()
        self.default_editor_cb.addItems([
            "Ask every time",
            "Open in VS Code",
            "Open in Built-in Editor",
            "Download only"
        ])
        editor_group_layout.addWidget(self.default_editor_cb, 0, 1)
        
        self.auto_upload_cb = QCheckBox("Auto-upload on file change (VS Code mode)")
        editor_group_layout.addWidget(self.auto_upload_cb, 1, 0, 1, 2)
        
        self.confirm_upload_cb = QCheckBox("Confirm before uploading changes")
        editor_group_layout.addWidget(self.confirm_upload_cb, 2, 0, 1, 2)
        
        editor_group.setLayout(editor_group_layout)
        editor_layout.addWidget(editor_group)
        
        editor_layout.addStretch()
        
        # Folder Sync Tab
        sync_tab = QWidget()
        sync_layout = QVBoxLayout(sync_tab)
        
        # Sync Settings
        sync_group = QGroupBox("Folder Sync Settings")
        sync_group_layout = QGridLayout()
        
        sync_group_layout.addWidget(QLabel("Exclude patterns (one per line):"), 0, 0, 1, 2)
        self.exclude_patterns_edit = QTextEdit()
        self.exclude_patterns_edit.setMaximumHeight(100)
        sync_group_layout.addWidget(self.exclude_patterns_edit, 1, 0, 1, 2)
        
        sync_group_layout.addWidget(QLabel("Sync frequency (seconds):"), 2, 0)
        self.sync_frequency_spin = QComboBox()
        self.sync_frequency_spin.addItems(["0.5", "1", "2", "3", "5", "10"])
        sync_group_layout.addWidget(self.sync_frequency_spin, 2, 1)
        
        sync_group.setLayout(sync_group_layout)
        sync_layout.addWidget(sync_group)
        sync_layout.addStretch()
        
        # About Tab
        about_tab = QWidget()
        about_layout = QVBoxLayout(about_tab)
        
        about_text = QLabel("""
            <h2>SSH/SFTP Manager</h2>
            <p>Version 2.1</p>
            <p>A professional SSH and SFTP client with full terminal emulation.</p>
            <br>
            <h3>VS Code Integration:</h3>
            <ul>
                <li>Open single files in VS Code with auto-sync</li>
                <li>Open entire folders in VS Code with real-time sync</li>
                <li>Set custom VS Code executable path</li>
                <li>Automatic file change detection and upload</li>
            </ul>
            <br>
            <h3>Features:</h3>
            <ul>
                <li>Full terminal emulation with ANSI color support</li>
                <li>SFTP file browser with multi-selection</li>
                <li>Built-in file editor</li>
                <li>VS Code integration with auto-sync</li>
                <li>Real-time folder synchronization</li>
                <li>Support for 50+ programming file types</li>
                <li>Multi-file selection with ZIP download support</li>
            </ul>
        """)
        about_text.setWordWrap(True)
        about_text.setStyleSheet("color: #cccccc;")
        about_layout.addWidget(about_text)
        about_layout.addStretch()
        
        tabs.addTab(editor_tab, "Editor")
        tabs.addTab(sync_tab, "Folder Sync")
        tabs.addTab(about_tab, "About")
        
        layout.addWidget(tabs)
        
        # Buttons
        button_box = QDialogButtonBox()
        btn_save = QPushButton("Save Settings")
        btn_save.clicked.connect(self.save_settings)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        button_box.addButton(btn_save, QDialogButtonBox.AcceptRole)
        button_box.addButton(btn_cancel, QDialogButtonBox.RejectRole)
        
        layout.addWidget(button_box)
        
        self.setLayout(layout)
    
    def load_current_settings(self):
        """Load current settings into UI"""
        self.use_custom_vscode_cb.setChecked(self.settings.get('use_custom_vscode', False))
        self.vscode_path_le.setText(self.settings.get('vscode_path', ''))
        self.vscode_path_le.setEnabled(self.settings.get('use_custom_vscode', False))
        
        default_editor = self.settings.get('default_editor', 'ask')
        editor_index = {
            'ask': 0,
            'vscode': 1,
            'builtin': 2,
            'download': 3
        }.get(default_editor, 0)
        self.default_editor_cb.setCurrentIndex(editor_index)
        
        self.auto_upload_cb.setChecked(self.settings.get('auto_upload', True))
        self.confirm_upload_cb.setChecked(self.settings.get('confirm_upload', True))
        
        # Load exclude patterns
        exclude_patterns = self.settings.get('exclude_patterns', [])
        self.exclude_patterns_edit.setPlainText('\n'.join(exclude_patterns))
        
        # Load sync frequency
        freq = str(self.settings.get('sync_frequency', 1000) / 1000)
        index = self.sync_frequency_spin.findText(freq)
        if index >= 0:
            self.sync_frequency_spin.setCurrentIndex(index)
        
        self.update_vscode_status()
    
    def on_custom_vscode_toggled(self, checked):
        """Enable/disable VS Code path field based on checkbox"""
        self.vscode_path_le.setEnabled(checked)
    
    def browse_vscode(self):
        """Browse for VS Code executable"""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select VS Code Executable",
            "C:\\Program Files\\Microsoft VS Code\\",
            "Executable Files (*.exe);;All Files (*.*)"
        )
        if file_path:
            self.vscode_path_le.setText(file_path)
            self.update_vscode_status()
    
    def test_vscode(self):
        """Test if VS Code can be launched"""
        vscode_cmd = self.get_test_command()
        try:
            if os.name == 'nt':  # Windows
                result = subprocess.run([vscode_cmd, '--version'], capture_output=True, timeout=5, shell=False)
                if result.returncode == 0:
                    self.vscode_status.setText("✅ VS Code is working!")
                    self.vscode_status.setStyleSheet("color: #4CAF50; font-size: 10px;")
                else:
                    self.vscode_status.setText("❌ VS Code test failed")
                    self.vscode_status.setStyleSheet("color: #f44336; font-size: 10px;")
            else:  # Linux/Mac
                subprocess.run([vscode_cmd, '--version'], capture_output=True, timeout=5)
                self.vscode_status.setText("✅ VS Code is working!")
                self.vscode_status.setStyleSheet("color: #4CAF50; font-size: 10px;")
        except FileNotFoundError:
            self.vscode_status.setText("❌ VS Code not found. Please check the path.")
            self.vscode_status.setStyleSheet("color: #f44336; font-size: 10px;")
        except Exception as e:
            self.vscode_status.setText(f"⚠️ Error: {str(e)[:50]}")
            self.vscode_status.setStyleSheet("color: #ff9800; font-size: 10px;")
    
    def get_test_command(self):
        """Get command to test VS Code"""
        if self.use_custom_vscode_cb.isChecked() and self.vscode_path_le.text():
            return self.vscode_path_le.text()
        return 'code'
    
    def update_vscode_status(self):
        """Update VS Code status indicator"""
        if self.use_custom_vscode_cb.isChecked() and self.vscode_path_le.text():
            if os.path.exists(self.vscode_path_le.text()):
                self.vscode_status.setText("✅ Custom VS Code path is valid")
                self.vscode_status.setStyleSheet("color: #4CAF50; font-size: 10px;")
            else:
                self.vscode_status.setText("⚠️ Custom path does not exist")
                self.vscode_status.setStyleSheet("color: #ff9800; font-size: 10px;")
        else:
            self.vscode_status.setText("ℹ️ Using 'code' from system PATH")
            self.vscode_status.setStyleSheet("color: #2196F3; font-size: 10px;")
    
    def save_settings(self):
        """Save settings to configuration"""
        editor_map = {
            0: 'ask',
            1: 'vscode',
            2: 'builtin',
            3: 'download'
        }
        
        self.settings.set('use_custom_vscode', self.use_custom_vscode_cb.isChecked())
        self.settings.set('vscode_path', self.vscode_path_le.text())
        self.settings.set('default_editor', editor_map[self.default_editor_cb.currentIndex()])
        self.settings.set('auto_upload', self.auto_upload_cb.isChecked())
        self.settings.set('confirm_upload', self.confirm_upload_cb.isChecked())
        
        # Save exclude patterns
        patterns = [p.strip() for p in self.exclude_patterns_edit.toPlainText().split('\n') if p.strip()]
        self.settings.set('exclude_patterns', patterns)
        
        # Save sync frequency
        freq = float(self.sync_frequency_spin.currentText()) * 1000
        self.settings.set('sync_frequency', freq)
        
        QMessageBox.information(self, "Settings Saved", "Settings have been saved successfully!")
        self.accept()

class SSHConnection:
    """Handle SSH and SFTP connections"""
    def __init__(self):
        self.ssh_client = None
        self.sftp_client = None
        self.is_connected = False
        
    def connect(self, hostname, username, password, port=22):
        try:
            self.ssh_client = paramiko.SSHClient()
            self.ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            self.ssh_client.connect(
                hostname=hostname,
                username=username,
                password=password,
                port=port,
                timeout=10
            )
            self.sftp_client = self.ssh_client.open_sftp()
            self.is_connected = True
            return True, "Connected successfully!"
        except Exception as e:
            self.is_connected = False
            return False, f"Connection failed: {str(e)}"
    
    def disconnect(self):
        if self.sftp_client:
            self.sftp_client.close()
        if self.ssh_client:
            self.ssh_client.close()
        self.is_connected = False
    
    def list_directory(self, path='.'):
        if not self.is_connected:
            return []
        try:
            items = self.sftp_client.listdir_attr(path)
            file_list = []
            for item in items:
                file_list.append({
                    'name': item.filename,
                    'size': item.st_size,
                    'is_dir': (item.st_mode & 0o40000) != 0,
                    'mtime': datetime.fromtimestamp(item.st_mtime),
                    'permissions': oct(item.st_mode)[-3:]
                })
            return sorted(file_list, key=lambda x: (not x['is_dir'], x['name']))
        except Exception as e:
            return []
    
    def download_file(self, remote_path, local_path):
        try:
            self.sftp_client.get(remote_path, local_path)
            return True, f"Downloaded: {remote_path}"
        except Exception as e:
            return False, f"Download failed: {str(e)}"
    
    def upload_file(self, local_path, remote_path):
        try:
            # Ensure remote directory exists
            remote_dir = os.path.dirname(remote_path)
            if remote_dir:
                try:
                    self.sftp_client.stat(remote_dir)
                except:
                    # Create directories recursively
                    current_path = ''
                    for part in remote_dir.split('/'):
                        if part:
                            current_path += '/' + part
                            try:
                                self.sftp_client.stat(current_path)
                            except:
                                self.sftp_client.mkdir(current_path)
            
            self.sftp_client.put(local_path, remote_path)
            return True, f"Uploaded: {local_path}"
        except Exception as e:
            return False, f"Upload failed: {str(e)}"
    
    def read_file_content(self, remote_path):
        """Read file content from remote server"""
        try:
            with self.sftp_client.open(remote_path, 'r') as f:
                return f.read().decode('utf-8', errors='ignore')
        except Exception as e:
            return None
    
    def write_file_content(self, remote_path, content):
        """Write content to remote file"""
        try:
            # Ensure directory exists
            remote_dir = os.path.dirname(remote_path)
            if remote_dir:
                try:
                    self.sftp_client.stat(remote_dir)
                except:
                    # Create directories recursively
                    current_path = ''
                    for part in remote_dir.split('/'):
                        if part:
                            current_path += '/' + part
                            try:
                                self.sftp_client.stat(current_path)
                            except:
                                self.sftp_client.mkdir(current_path)
            
            with self.sftp_client.open(remote_path, 'w') as f:
                f.write(content)
            return True, "File saved successfully!"
        except Exception as e:
            return False, f"Failed to save: {str(e)}"
    
    def download_folder(self, remote_path, local_path):
        """Download entire folder recursively"""
        try:
            os.makedirs(local_path, exist_ok=True)
            items = self.sftp_client.listdir_attr(remote_path)
            
            for item in items:
                remote_item = f"{remote_path}/{item.filename}"
                local_item = os.path.join(local_path, item.filename)
                
                if item.st_mode & 0o40000:  # Directory
                    self.download_folder(remote_item, local_item)
                else:  # File
                    self.sftp_client.get(remote_item, local_item)
            
            return True, f"Downloaded folder: {remote_path}"
        except Exception as e:
            return False, f"Failed to download folder: {str(e)}"
    
    def create_directory(self, path):
        try:
            self.sftp_client.mkdir(path)
            return True, f"Created directory: {path}"
        except Exception as e:
            return False, f"Failed to create directory: {str(e)}"
    
    def delete_item(self, path):
        try:
            try:
                self.sftp_client.rmdir(path)
            except:
                self.sftp_client.remove(path)
            return True, f"Deleted: {path}"
        except Exception as e:
            return False, f"Failed to delete: {str(e)}"
    
    def rename_item(self, old_path, new_path):
        try:
            self.sftp_client.rename(old_path, new_path)
            return True, f"Renamed: {old_path} -> {new_path}"
        except Exception as e:
            return False, f"Failed to rename: {str(e)}"

class FileEditDialog(QDialog):
    """Dialog for editing files with save and upload functionality"""
    def __init__(self, remote_path, content, ssh_connection, settings, parent=None):
        super().__init__(parent)
        self.remote_path = remote_path
        self.original_content = content
        self.current_content = content
        self.ssh = ssh_connection
        self.settings = settings
        self.temp_file = None
        self.watcher_thread = None
        self.init_ui()
        
    def init_ui(self):
        self.setWindowTitle(f'Editing: {os.path.basename(self.remote_path)}')
        self.setGeometry(200, 200, 800, 600)
        
        layout = QVBoxLayout()
        
        # Info label
        info_label = QLabel(f'Remote file: {self.remote_path}')
        info_label.setStyleSheet("font-weight: bold; padding: 5px; color: #ffffff;")
        
        # Text editor
        self.text_edit = QTextEdit()
        self.text_edit.setPlainText(self.original_content)
        self.text_edit.setFont(QFont("Courier New", 11))
        self.text_edit.setStyleSheet("""
            QTextEdit {
                background-color: #1e1e1e;
                color: #d4d4d4;
                border: 1px solid #3c3c3c;
            }
        """)
        
        # Buttons
        button_box = QDialogButtonBox()
        save_and_upload_btn = QPushButton('💾 Save & Upload')
        save_and_upload_btn.clicked.connect(self.save_and_upload)
        open_vscode_btn = QPushButton('📝 Open in VS Code')
        open_vscode_btn.clicked.connect(self.open_in_vscode)
        cancel_btn = QPushButton('Cancel')
        cancel_btn.clicked.connect(self.reject)
        
        button_box.addButton(save_and_upload_btn, QDialogButtonBox.ActionRole)
        button_box.addButton(open_vscode_btn, QDialogButtonBox.ActionRole)
        button_box.addButton(cancel_btn, QDialogButtonBox.RejectRole)
        
        layout.addWidget(info_label)
        layout.addWidget(self.text_edit)
        layout.addWidget(button_box)
        
        self.setLayout(layout)
        
    def save_and_upload(self):
        """Save changes and upload back to server"""
        self.current_content = self.text_edit.toPlainText()
        if self.current_content != self.original_content:
            success, msg = self.ssh.write_file_content(self.remote_path, self.current_content)
            if success:
                QMessageBox.information(self, 'Success', f'File saved and uploaded successfully!\n{msg}')
                self.accept()
            else:
                QMessageBox.critical(self, 'Error', msg)
        else:
            QMessageBox.information(self, 'No Changes', 'No changes detected.')
            self.accept()
    
    def open_in_vscode(self):
        """Save to temp file, open in VS Code, monitor for changes"""
        self.current_content = self.text_edit.toPlainText()
        
        # Create temporary file
        with tempfile.NamedTemporaryFile(mode='w', suffix=os.path.basename(self.remote_path), 
                                         delete=False, encoding='utf-8') as tmp:
            tmp.write(self.current_content)
            self.temp_file = tmp.name
        
        # Get VS Code command from settings
        vscode_cmd = self.settings.get_vscode_command()
        
        # Open in VS Code
        try:
            subprocess.Popen([vscode_cmd, self.temp_file], shell=False)
            
            # Create watcher thread if auto-upload is enabled
            auto_upload = self.settings.get('auto_upload', True)
            if auto_upload:
                self.watcher_thread = FileWatcherThread(self.temp_file, self.remote_path, self.ssh, self.settings)
                self.watcher_thread.file_changed.connect(self.on_file_changed)
                self.watcher_thread.start()
            
            # Show info message
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle('VS Code Opened')
            msg_box.setText(f'File opened in VS Code.\n\n'
                          f'Temp file: {self.temp_file}\n\n')
            
            if auto_upload:
                msg_box.setInformativeText(f'✅ Auto-upload is ENABLED\n\n'
                                         f'When you save in VS Code, the changes will be '
                                         f'automatically uploaded to the server.')
            else:
                msg_box.setInformativeText(f'⚠️ Auto-upload is DISABLED\n\n'
                                         f'You will need to manually upload changes.')
            
            msg_box.setStandardButtons(QMessageBox.Ok)
            msg_box.exec_()
            
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, 'Error', 
                f'Failed to open VS Code: {str(e)}\n\n'
                f'Please check:\n'
                f'1. VS Code is installed\n'
                f'2. VS Code path is correct in Settings\n'
                f'3. Or add "code" to your system PATH')
    
    def on_file_changed(self):
        """Handle file change detected"""
        confirm = self.settings.get('confirm_upload', True)
        
        should_upload = True
        if confirm:
            reply = QMessageBox.question(self, 'File Changed', 
                'Changes detected in VS Code! Do you want to upload them to the server?',
                QMessageBox.Yes | QMessageBox.No)
            
            if reply == QMessageBox.No:
                should_upload = False
        
        if should_upload:
            try:
                with open(self.temp_file, 'r', encoding='utf-8') as f:
                    new_content = f.read()
                
                success, msg = self.ssh.write_file_content(self.remote_path, new_content)
                if success:
                    if not confirm:
                        # Show brief notification
                        pass
                    else:
                        QMessageBox.information(self, 'Success', 'File uploaded to server!')
                    self.current_content = new_content
                    self.text_edit.setPlainText(new_content)
                else:
                    QMessageBox.critical(self, 'Error', msg)
            except Exception as e:
                QMessageBox.critical(self, 'Error', f'Failed to read temp file: {str(e)}')
    
    def closeEvent(self, event):
        """Clean up temp file and watcher thread"""
        if self.watcher_thread:
            self.watcher_thread.stop()
            self.watcher_thread.wait()
        if self.temp_file and os.path.exists(self.temp_file):
            try:
                os.unlink(self.temp_file)
            except:
                pass
        event.accept()

class FileWatcherThread(QThread):
    """Thread to watch for file changes"""
    file_changed = pyqtSignal()
    
    def __init__(self, filepath, remote_path, ssh_connection, settings):
        super().__init__()
        self.filepath = filepath
        self.remote_path = remote_path
        self.ssh = ssh_connection
        self.settings = settings
        self.running = True
        self.last_mtime = None
        
    def run(self):
        while self.running:
            try:
                if os.path.exists(self.filepath):
                    current_mtime = os.path.getmtime(self.filepath)
                    if self.last_mtime is None:
                        self.last_mtime = current_mtime
                    elif current_mtime != self.last_mtime:
                        self.last_mtime = current_mtime
                        self.file_changed.emit()
                        # Wait a bit to avoid multiple signals
                        self.msleep(1000)
            except:
                pass
            self.msleep(500)  # Check every 500ms
    
    def stop(self):
        self.running = False

class SSHThread(QThread):
    """SSH terminal thread with pyte emulation"""
    screen_updated = pyqtSignal(str)  # HTML formatted screen
    
    def __init__(self, ssh_connection):
        super().__init__()
        self.ssh = ssh_connection
        self.channel = None
        self.running = True
        # Create a pyte screen (80x24 initial)
        self.screen = pyte.Screen(80, 24)
        self.stream = pyte.Stream(self.screen)
        self.lock = threading.Lock()
        
    def run(self):
        if not self.ssh.is_connected:
            return
        try:
            self.channel = self.ssh.ssh_client.invoke_shell(term='xterm-256color')
            self.channel.resize_pty(width=80, height=24)
            
            while self.running:
                if self.channel.recv_ready():
                    data = self.channel.recv(4096)
                    try:
                        decoded = data.decode('utf-8', errors='ignore')
                        with self.lock:
                            self.stream.feed(decoded)
                        self.screen_updated.emit(self.get_screen_html())
                    except Exception as e:
                        print(f"Terminal decode error: {e}")
                if self.channel.exit_status_ready():
                    break
                self.msleep(50)
        except Exception as e:
            print(f"SSH Thread error: {e}")
    
    def send_command(self, command):
        if self.channel:
            try:
                self.channel.send(command + '\n')
            except:
                pass
    
    def resize_terminal(self, width, height):
        """Resize the pseudo-terminal and pyte screen"""
        with self.lock:
            self.screen.resize(lines=height, columns=width)
        if self.channel:
            try:
                self.channel.resize_pty(width=width, height=height)
            except:
                pass
    
    def get_screen_html(self):
        """Render current pyte screen as HTML with colors"""
        with self.lock:
            lines = []
            # ANSI color mapping (16 colors)
            ansi_colors = [
                "#000000", "#cd0000", "#00cd00", "#cdcd00",
                "#0000ee", "#cd00cd", "#00cdcd", "#e5e5e5",
                "#7f7f7f", "#ff0000", "#00ff00", "#ffff00",
                "#5c5cff", "#ff00ff", "#00ffff", "#ffffff"
            ]
            for y in range(self.screen.lines):
                line_html = []
                for x in range(self.screen.columns):
                    char = self.screen.buffer[y][x]
                    fg = char.fg
                    bg = char.bg
                    style_parts = []
                    if isinstance(fg, int) and 0 <= fg <= 15:
                        style_parts.append(f"color: {ansi_colors[fg]}")
                    if isinstance(bg, int) and 0 <= bg <= 15:
                        style_parts.append(f"background-color: {ansi_colors[bg]}")
                    if char.bold:
                        style_parts.append("font-weight: bold")
                    ch = char.data
                    # Escape HTML
                    if ch == '&':
                        ch = '&amp;'
                    elif ch == '<':
                        ch = '&lt;'
                    elif ch == '>':
                        ch = '&gt;'
                    if style_parts:
                        line_html.append(f'<span style="{"; ".join(style_parts)}">{ch}</span>')
                    else:
                        line_html.append(ch)
                lines.append(''.join(line_html))
            return '\n'.join(lines)
    
    def stop(self):
        self.running = False
        if self.channel:
            try:
                self.channel.close()
            except:
                pass

class TerminalWidget(QWidget):
    """Custom terminal widget that displays pyte screen as HTML"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ssh_thread = None
        self.init_ui()
        
    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        # Header
        self.header = QLabel("💻 SSH Terminal (Dark Mode)")
        self.header.setStyleSheet("background-color: #2d2d2d; color: #ffffff; padding: 5px; font-weight: bold;")
        
        # Terminal display using QTextEdit for HTML
        self.display = QTextEdit()
        self.display.setReadOnly(True)
        self.display.setFont(QFont("Courier New", 10))
        self.display.setStyleSheet("""
            QTextEdit {
                background-color: #0e0e0e;
                color: #d4d4d4;
                border: none;
            }
        """)
        self.display.document().setDefaultStyleSheet("""
            body, pre {
                font-family: 'Courier New', monospace;
                font-size: 10pt;
                margin: 0;
                padding: 2px;
            }
        """)
        
        # Command input line
        input_layout = QHBoxLayout()
        input_layout.addWidget(QLabel("$>"))
        self.command_input = QLineEdit()
        self.command_input.setPlaceholderText("Enter command...")
        self.command_input.setStyleSheet("""
            QLineEdit {
                background-color: #2d2d2d;
                color: #ffffff;
                border: 1px solid #3c3c3c;
                padding: 5px;
            }
        """)
        self.command_input.returnPressed.connect(self.send_command)
        input_layout.addWidget(self.command_input)
        
        layout.addWidget(self.header)
        layout.addWidget(self.display)
        layout.addLayout(input_layout)
        
        # Timer to handle terminal resizing
        self.resize_timer = QTimer()
        self.resize_timer.timeout.connect(self.check_resize)
        self.resize_timer.start(200)
        self.last_width = 80
        self.last_height = 24
    
    def set_ssh_thread(self, thread):
        self.ssh_thread = thread
        thread.screen_updated.connect(self.update_screen)
        self.check_resize()  # Initial resize
    
    def check_resize(self):
        """Check if terminal size changed and resize if needed"""
        if not self.ssh_thread:
            return
        # Estimate columns/rows
        fm = self.display.fontMetrics()
        char_width = fm.horizontalAdvance('W')
        char_height = fm.height()
        if char_width <= 0 or char_height <= 0:
            return
        viewport = self.display.viewport()
        available_width = viewport.width() - 10
        available_height = viewport.height() - 10
        cols = max(20, available_width // char_width)
        rows = max(10, available_height // char_height)
        if cols != self.last_width or rows != self.last_height:
            self.last_width = cols
            self.last_height = rows
            self.ssh_thread.resize_terminal(cols, rows)
    
    def update_screen(self, html_content):
        """Update terminal display"""
        if not html_content:
            return
        # Wrap in pre to preserve spacing
        full_html = f"<pre style='margin:0; padding:2px;'>{html_content}</pre>"
        self.display.setHtml(full_html)
        # Auto-scroll to bottom
        scrollbar = self.display.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
    
    def send_command(self):
        cmd = self.command_input.text()
        if cmd and self.ssh_thread:
            self.ssh_thread.send_command(cmd)
            self.command_input.clear()

class ConnectionDialog(QWidget):
    """Connection dialog with dark theme"""
    def __init__(self):
        super().__init__()
        self.ssh_connection = SSHConnection()
        self.settings = Settings()
        self.init_ui()
        
    def init_ui(self):
        self.setWindowTitle('SSH/SFTP Connection')
        self.setFixedSize(450, 420)
        self.setStyleSheet("background-color: #1e1e1e; color: #ffffff;")
        
        layout = QVBoxLayout()
        
        title = QLabel('🔐 SSH Connection Manager')
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-size: 18px; font-weight: bold; padding: 20px; color: #ffffff;")
        
        form_group = QGroupBox("Connection Details")
        form_group.setStyleSheet("QGroupBox { color: #ffffff; border: 1px solid #3c3c3c; }")
        form_layout = QGridLayout()
        
        lbl_server = QLabel('Server IP / Hostname:')
        lbl_server.setStyleSheet("color: #ffffff;")
        self.txt_server = QLineEdit()
        self.txt_server.setPlaceholderText('e.g., 192.168.1.100')
        self.txt_server.setStyleSheet("background-color: #2d2d2d; color: #ffffff; border: 1px solid #3c3c3c;")
        
        lbl_port = QLabel('Port:')
        lbl_port.setStyleSheet("color: #ffffff;")
        self.txt_port = QLineEdit('22')
        self.txt_port.setStyleSheet("background-color: #2d2d2d; color: #ffffff; border: 1px solid #3c3c3c;")
        
        lbl_username = QLabel('Username:')
        lbl_username.setStyleSheet("color: #ffffff;")
        self.txt_username = QLineEdit()
        self.txt_username.setPlaceholderText('e.g., root, ubuntu')
        self.txt_username.setStyleSheet("background-color: #2d2d2d; color: #ffffff; border: 1px solid #3c3c3c;")
        
        lbl_password = QLabel('Password:')
        lbl_password.setStyleSheet("color: #ffffff;")
        self.txt_password = QLineEdit()
        self.txt_password.setEchoMode(QLineEdit.Password)
        self.txt_password.setStyleSheet("background-color: #2d2d2d; color: #ffffff; border: 1px solid #3c3c3c;")
        
        form_layout.addWidget(lbl_server, 0, 0)
        form_layout.addWidget(self.txt_server, 0, 1)
        form_layout.addWidget(lbl_port, 1, 0)
        form_layout.addWidget(self.txt_port, 1, 1)
        form_layout.addWidget(lbl_username, 2, 0)
        form_layout.addWidget(self.txt_username, 2, 1)
        form_layout.addWidget(lbl_password, 3, 0)
        form_layout.addWidget(self.txt_password, 3, 1)
        form_group.setLayout(form_layout)
        
        self.status_label = QLabel('Ready to connect')
        self.status_label.setStyleSheet("color: #cccccc; padding: 10px;")
        
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet("QProgressBar::chunk { background-color: #4CAF50; }")
        
        # Settings button
        btn_settings = QPushButton('⚙️ Settings')
        btn_settings.clicked.connect(self.open_settings)
        btn_settings.setStyleSheet("""
            QPushButton {
                background-color: #555;
                color: white;
                padding: 10px;
                font-size: 14px;
                border: none;
            }
            QPushButton:hover { background-color: #666; }
        """)
        
        btn_connect = QPushButton('🚀 Connect')
        btn_connect.clicked.connect(self.connect_to_server)
        btn_connect.setStyleSheet("""
            QPushButton {
                background-color: #4CAF50;
                color: white;
                padding: 10px;
                font-size: 14px;
                font-weight: bold;
                border: none;
            }
            QPushButton:hover { background-color: #45a049; }
        """)
        
        btn_cancel = QPushButton('Cancel')
        btn_cancel.clicked.connect(self.close)
        btn_cancel.setStyleSheet("""
            QPushButton {
                background-color: #d32f2f;
                color: white;
                padding: 10px;
                border: none;
            }
            QPushButton:hover { background-color: #f44336; }
        """)
        
        button_layout = QHBoxLayout()
        button_layout.addWidget(btn_settings)
        button_layout.addWidget(btn_connect)
        button_layout.addWidget(btn_cancel)
        
        layout.addWidget(title)
        layout.addWidget(form_group)
        layout.addWidget(self.status_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(QLabel('💡 Tip: Default SSH port is 22'))
        layout.addLayout(button_layout)
        
        self.setLayout(layout)
        self.load_settings()
    
    def open_settings(self):
        """Open settings dialog"""
        dialog = SettingsDialog(self.settings, self)
        dialog.exec_()
    
    def load_settings(self):
        try:
            with open('ssh_settings.txt', 'r') as f:
                lines = f.readlines()
                if len(lines) >= 3:
                    self.txt_server.setText(lines[0].strip())
                    self.txt_port.setText(lines[1].strip())
                    self.txt_username.setText(lines[2].strip())
        except:
            pass
    
    def save_settings(self):
        try:
            with open('ssh_settings.txt', 'w') as f:
                f.write(f"{self.txt_server.text()}\n")
                f.write(f"{self.txt_port.text()}\n")
                f.write(f"{self.txt_username.text()}\n")
        except:
            pass
    
    def connect_to_server(self):
        server = self.txt_server.text().strip()
        port = int(self.txt_port.text().strip())
        username = self.txt_username.text().strip()
        password = self.txt_password.text()
        
        if not all([server, username, password]):
            self.status_label.setText('❌ Please fill all fields')
            self.status_label.setStyleSheet("color: red; padding: 10px;")
            return
        
        self.progress_bar.setVisible(True)
        self.status_label.setText('🔌 Connecting to server...')
        self.status_label.setStyleSheet("color: #ffaa00; padding: 10px;")
        
        success, message = self.ssh_connection.connect(server, username, password, port)
        
        if success:
            self.status_label.setText('✅ ' + message)
            self.status_label.setStyleSheet("color: green; padding: 10px;")
            self.save_settings()
            self.main_window = MainApplication(self.ssh_connection, self.settings)
            self.main_window.show()
            self.close()
        else:
            self.status_label.setText('❌ ' + message)
            self.status_label.setStyleSheet("color: red; padding: 10px;")
            self.progress_bar.setVisible(False)

class MainApplication(QMainWindow):
    def __init__(self, ssh_connection, settings):
        super().__init__()
        self.ssh = ssh_connection
        self.settings = settings
        self.current_path = '/home/'
        self.ssh_thread = None
        self.download_thread = None
        self.progress_dialog = None
        self.sync_threads = {}  # Track active sync threads
        self.init_ui()
        self.load_files()
        self.start_ssh_terminal()
    
    def init_ui(self):
        self.setWindowTitle(f'SSH/SFTP Manager - Connected to {self.ssh.ssh_client.get_transport().getpeername()[0]}')
        self.setGeometry(100, 100, 1200, 800)
        
        # Global dark theme
        self.setStyleSheet("""
            QMainWindow { background-color: #1e1e1e; }
            QPushButton {
                background-color: #0e639c;
                color: white;
                border: none;
                padding: 8px 15px;
                border-radius: 4px;
            }
            QPushButton:hover { background-color: #1177bb; }
            QLineEdit, QTextEdit, QPlainTextEdit {
                background-color: #2d2d2d;
                color: #ffffff;
                border: 1px solid #3c3c3c;
                border-radius: 3px;
            }
            QTreeWidget {
                background-color: #252526;
                color: #cccccc;
                alternate-background-color: #2d2d2d;
                border: 1px solid #3c3c3c;
            }
            QTreeWidget::item:selected { background-color: #094771; }
            QHeaderView::section {
                background-color: #3c3c3c;
                color: white;
                padding: 4px;
            }
            QStatusBar { background-color: #007acc; color: white; }
            QSplitter::handle { background-color: #3c3c3c; }
        """)
        
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        
        # Toolbar
        toolbar = self.create_toolbar()
        main_layout.addWidget(toolbar)
        
        splitter = QSplitter(Qt.Vertical)
        
        # SFTP file browser with multi-selection
        file_browser = self.create_file_browser()
        splitter.addWidget(file_browser)
        
        # Terminal widget
        self.terminal_widget = TerminalWidget()
        splitter.addWidget(self.terminal_widget)
        
        splitter.setSizes([500, 300])
        main_layout.addWidget(splitter)
        
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage('Connected and ready')
        
        # Timer for status updates
        self.status_timer = QTimer()
        self.status_timer.timeout.connect(self.update_status)
        self.status_timer.start(1000)
    
    def update_status(self):
        """Update status bar with active sync info"""
        if self.sync_threads:
            active_count = len([t for t in self.sync_threads.values() if t.isRunning()])
            if active_count > 0:
                self.status_bar.showMessage(f"Active folder syncs: {active_count}", 2000)
    
    def create_toolbar(self):
        toolbar = QWidget()
        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(5, 5, 5, 5)
        
        self.path_edit = QLineEdit(self.current_path)
        self.path_edit.returnPressed.connect(self.navigate_to_path)
        
        btn_up = QPushButton('⬆️ Up')
        btn_up.clicked.connect(self.go_up)
        btn_home = QPushButton('🏠 Home')
        btn_home.clicked.connect(self.go_home)
        btn_refresh = QPushButton('🔄 Refresh')
        btn_refresh.clicked.connect(self.load_files)
        btn_upload = QPushButton('📤 Upload File')
        btn_upload.clicked.connect(self.upload_file)
        btn_new_dir = QPushButton('📁 New Directory')
        btn_new_dir.clicked.connect(self.create_new_directory)
        btn_settings = QPushButton('⚙️ Settings')
        btn_settings.clicked.connect(self.open_settings)
        
        # Multi-selection buttons
        btn_download_selected = QPushButton('📥 Download Selected')
        btn_download_selected.clicked.connect(self.download_selected_files)
        btn_zip_selected = QPushButton('📦 Zip & Download Selected')
        btn_zip_selected.clicked.connect(self.zip_and_download_selected)
        
        # Folder sync buttons
        btn_open_folder_vscode = QPushButton('📁 Open Folder in VS Code')
        btn_open_folder_vscode.clicked.connect(self.open_folder_in_vscode)
        btn_stop_sync = QPushButton('⏹️ Stop Sync')
        btn_stop_sync.clicked.connect(self.stop_folder_sync)
        
        layout.addWidget(QLabel('📍'))
        layout.addWidget(self.path_edit)
        layout.addWidget(btn_up)
        layout.addWidget(btn_home)
        layout.addWidget(btn_refresh)
        layout.addWidget(btn_upload)
        layout.addWidget(btn_new_dir)
        layout.addWidget(btn_download_selected)
        layout.addWidget(btn_zip_selected)
        layout.addWidget(btn_open_folder_vscode)
        layout.addWidget(btn_stop_sync)
        layout.addWidget(btn_settings)
        layout.addStretch()
        
        conn_info = QLabel(f'🔗 {self.ssh.ssh_client.get_transport().getpeername()[0]}')
        conn_info.setStyleSheet("color: #ffffff;")
        layout.addWidget(conn_info)
        
        return toolbar
    
    def create_file_browser(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.file_tree = QTreeWidget()
        self.file_tree.setHeaderLabels(['Name', 'Size', 'Modified', 'Permissions'])
        self.file_tree.setColumnWidth(0, 300)
        self.file_tree.setColumnWidth(1, 100)
        self.file_tree.setColumnWidth(2, 150)
        self.file_tree.setColumnWidth(3, 100)
        
        # Enable multi-selection
        self.file_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        
        self.file_tree.itemDoubleClicked.connect(self.on_item_double_click)
        self.file_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.file_tree.customContextMenuRequested.connect(self.show_context_menu)
        layout.addWidget(self.file_tree)
        return widget
    
    def open_settings(self):
        """Open settings dialog"""
        dialog = SettingsDialog(self.settings, self)
        dialog.exec_()
    
    def open_folder_in_vscode(self):
        """Open selected folder in VS Code with real-time sync"""
        selected_items = self.file_tree.selectedItems()
        if not selected_items:
            QMessageBox.warning(self, 'No Selection', 'Please select a folder to open in VS Code.')
            return
        
        # Get the first selected folder
        item = selected_items[0]
        full_path = item.data(0, Qt.UserRole)
        is_dir = item.data(1, Qt.UserRole)
        
        if not is_dir:
            QMessageBox.warning(self, 'Not a Folder', 'Please select a folder, not a file.')
            return
        
        folder_name = os.path.basename(full_path)
        
        # Ask user if they want to download the folder first
        reply = QMessageBox.question(self, 'Open Folder', 
            f'Do you want to download the folder "{folder_name}" first?\n\n'
            f'This will create a local copy that will sync with the server.\n'
            f'Any changes you make will be automatically uploaded.',
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
        
        if reply == QMessageBox.Cancel:
            return
        
        # Create local temp directory
        temp_dir = tempfile.mkdtemp(prefix=f'ssh_sync_{folder_name}_')
        local_folder = os.path.join(temp_dir, folder_name)
        
        if reply == QMessageBox.Yes:
            # Download the folder
            self.status_bar.showMessage(f'Downloading folder: {folder_name}...')
            success, msg = self.ssh.download_folder(full_path, local_folder)
            if not success:
                QMessageBox.critical(self, 'Error', f'Failed to download folder: {msg}')
                shutil.rmtree(temp_dir, ignore_errors=True)
                return
            self.status_bar.showMessage(f'Folder downloaded: {folder_name}')
        
        # Open in VS Code
        vscode_cmd = self.settings.get_vscode_command()
        try:
            subprocess.Popen([vscode_cmd, local_folder], shell=False)
            
            # Start sync thread
            exclude_patterns = self.settings.get('exclude_patterns', [])
            sync_thread = FolderSyncThread(self.ssh, local_folder, full_path, exclude_patterns)
            sync_thread.status_update.connect(lambda msg: self.status_bar.showMessage(msg, 3000))
            sync_thread.file_synced.connect(lambda msg: self.status_bar.showMessage(msg, 2000))
            sync_thread.sync_complete.connect(lambda success, msg: self.on_sync_update(folder_name, success, msg))
            sync_thread.start()
            
            # Store sync thread for later cleanup
            self.sync_threads[local_folder] = sync_thread
            
            # Show info dialog
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle('Folder Sync Active')
            msg_box.setText(f'Folder "{folder_name}" is now open in VS Code!\n\n'
                          f'Local path: {local_folder}\n'
                          f'Remote path: {full_path}\n\n'
                          f'✅ Real-time sync is ACTIVE\n'
                          f'Changes you save in VS Code will be automatically uploaded to the server.\n\n'
                          f'Click "Stop Sync" button to stop syncing this folder.')
            msg_box.setStandardButtons(QMessageBox.Ok)
            msg_box.exec_()
            
        except Exception as e:
            QMessageBox.critical(self, 'Error', f'Failed to open VS Code: {str(e)}')
            shutil.rmtree(temp_dir, ignore_errors=True)
    
    def on_sync_update(self, folder_name, success, message):
        """Handle sync updates"""
        if success:
            self.status_bar.showMessage(f'[{folder_name}] {message}', 3000)
    
    def stop_folder_sync(self):
        """Stop all active folder syncs"""
        if not self.sync_threads:
            QMessageBox.information(self, 'No Active Sync', 'No folders are currently being synced.')
            return
        
        # Create dialog to select which sync to stop
        dialog = QDialog(self)
        dialog.setWindowTitle('Stop Folder Sync')
        dialog.setGeometry(400, 400, 400, 300)
        dialog.setStyleSheet("background-color: #2d2d2d; color: #ffffff;")
        
        layout = QVBoxLayout()
        layout.addWidget(QLabel('Select folder to stop syncing:'))
        
        list_widget = QListWidget()
        for local_path, thread in self.sync_threads.items():
            if thread.isRunning():
                folder_name = os.path.basename(local_path)
                item = QListWidgetItem(f"📁 {folder_name} - {local_path}")
                item.setData(Qt.UserRole, local_path)
                list_widget.addItem(item)
        
        layout.addWidget(list_widget)
        
        button_box = QDialogButtonBox()
        btn_stop = QPushButton('Stop Selected')
        btn_stop_all = QPushButton('Stop All')
        btn_cancel = QPushButton('Cancel')
        
        btn_stop.clicked.connect(lambda: stop_selected())
        btn_stop_all.clicked.connect(lambda: stop_all())
        btn_cancel.clicked.connect(dialog.reject)
        
        button_box.addButton(btn_stop, QDialogButtonBox.ActionRole)
        button_box.addButton(btn_stop_all, QDialogButtonBox.ActionRole)
        button_box.addButton(btn_cancel, QDialogButtonBox.RejectRole)
        
        layout.addWidget(button_box)
        dialog.setLayout(layout)
        
        def stop_selected():
            selected = list_widget.currentItem()
            if selected:
                local_path = selected.data(Qt.UserRole)
                if local_path in self.sync_threads:
                    self.sync_threads[local_path].stop()
                    self.sync_threads[local_path].wait()
                    del self.sync_threads[local_path]
                    # Clean up temp directory
                    try:
                        shutil.rmtree(local_path, ignore_errors=True)
                        shutil.rmtree(os.path.dirname(local_path), ignore_errors=True)
                    except:
                        pass
                    QMessageBox.information(dialog, 'Success', 'Folder sync stopped and cleaned up.')
                    dialog.accept()
        
        def stop_all():
            for local_path, thread in list(self.sync_threads.items()):
                if thread.isRunning():
                    thread.stop()
                    thread.wait()
                # Clean up temp directory
                try:
                    shutil.rmtree(local_path, ignore_errors=True)
                    shutil.rmtree(os.path.dirname(local_path), ignore_errors=True)
                except:
                    pass
            self.sync_threads.clear()
            QMessageBox.information(dialog, 'Success', 'All folder syncs stopped and cleaned up.')
            dialog.accept()
        
        dialog.exec_()
    
    def get_selected_files(self):
        """Get list of selected files (non-directories)"""
        selected_items = self.file_tree.selectedItems()
        files = []
        for item in selected_items:
            full_path = item.data(0, Qt.UserRole)
            is_dir = item.data(1, Qt.UserRole)
            if not is_dir:  # Only include files, not directories
                files.append({
                    'item': item,
                    'path': full_path,
                    'name': os.path.basename(full_path)
                })
        return files
    
    def download_selected_files(self):
        """Download selected files individually"""
        files = self.get_selected_files()
        if not files:
            QMessageBox.warning(self, 'No Selection', 'Please select at least one file to download.')
            return
        
        # Ask for download directory
        download_dir = QFileDialog.getExistingDirectory(self, 'Select Download Directory')
        if not download_dir:
            return
        
        # Prepare file list
        file_list = [(f['path'], f['name']) for f in files]
        
        # Create and start download thread
        self.download_thread = DownloadThread(self.ssh, file_list, download_dir, zip_mode=False)
        self.download_thread.progress.connect(self.update_download_progress)
        self.download_thread.status.connect(self.update_download_status)
        self.download_thread.finished.connect(self.download_finished)
        
        # Show progress dialog
        self.progress_dialog = QProgressDialog(f"Downloading {len(files)} files...", "Cancel", 0, len(files), self)
        self.progress_dialog.setWindowTitle('Download Progress')
        self.progress_dialog.setWindowModality(Qt.WindowModal)
        self.progress_dialog.canceled.connect(self.cancel_download)
        self.progress_dialog.show()
        
        self.download_thread.start()
    
    def zip_and_download_selected(self):
        """Zip selected files and download as a single zip"""
        files = self.get_selected_files()
        if not files:
            QMessageBox.warning(self, 'No Selection', 'Please select at least one file to zip and download.')
            return
        
        # Ask for download directory
        download_dir = QFileDialog.getExistingDirectory(self, 'Select Download Directory')
        if not download_dir:
            return
        
        # Prepare file list
        file_list = [(f['path'], f['name']) for f in files]
        
        # Create and start download thread
        self.download_thread = DownloadThread(self.ssh, file_list, download_dir, zip_mode=True)
        self.download_thread.progress.connect(self.update_download_progress)
        self.download_thread.status.connect(self.update_download_status)
        self.download_thread.finished.connect(self.download_finished)
        
        # Show progress dialog
        self.progress_dialog = QProgressDialog(f"Zipping {len(files)} files...", "Cancel", 0, len(files), self)
        self.progress_dialog.setWindowTitle('Zip Progress')
        self.progress_dialog.setWindowModality(Qt.WindowModal)
        self.progress_dialog.canceled.connect(self.cancel_download)
        self.progress_dialog.show()
        
        self.download_thread.start()
    
    def update_download_progress(self, current, total):
        """Update download progress"""
        if self.progress_dialog:
            self.progress_dialog.setValue(current)
            self.progress_dialog.setLabelText(f"Processing {current}/{total} files...")
    
    def update_download_status(self, status):
        """Update download status"""
        self.status_bar.showMessage(status, 2000)
    
    def cancel_download(self):
        """Cancel ongoing download"""
        if self.download_thread and self.download_thread.isRunning():
            self.download_thread.cancel()
            self.download_thread.wait()
            self.status_bar.showMessage('Download cancelled', 3000)
    
    def download_finished(self, success, message):
        """Handle download completion"""
        if self.progress_dialog:
            self.progress_dialog.close()
            self.progress_dialog = None
        
        if success:
            QMessageBox.information(self, 'Success', message)
            self.status_bar.showMessage(message, 5000)
        else:
            QMessageBox.critical(self, 'Error', message)
            self.status_bar.showMessage('Download failed', 3000)
    
    def show_context_menu(self, pos):
        """Show context menu with multi-selection support"""
        item = self.file_tree.itemAt(pos)
        if not item:
            return
        
        selected_files = self.get_selected_files()
        selected_items = self.file_tree.selectedItems()
        has_folder = any(item.data(1, Qt.UserRole) for item in selected_items)
        
        menu = QMenu()
        
        # Show different options based on selection
        if len(selected_files) > 1:
            # Multiple files selected
            download_all = QAction(f'📥 Download {len(selected_files)} files', self)
            download_all.triggered.connect(self.download_selected_files)
            zip_all = QAction(f'📦 Zip & Download {len(selected_files)} files', self)
            zip_all.triggered.connect(self.zip_and_download_selected)
            menu.addAction(download_all)
            menu.addAction(zip_all)
            menu.addSeparator()
            
            # Individual file actions
            delete = QAction('🗑️ Delete Selected', self)
            delete.triggered.connect(lambda: self.delete_selected_items(selected_files))
            menu.addAction(delete)
        elif len(selected_items) == 1:
            # Single item
            full_path = item.data(0, Qt.UserRole)
            is_dir = item.data(1, Qt.UserRole)
            
            if is_dir:
                # Folder actions
                open_vscode = QAction('📁 Open Folder in VS Code (Sync)', self)
                open_vscode.triggered.connect(lambda: self.open_folder_in_vscode())
                download_folder = QAction('📥 Download Folder', self)
                download_folder.triggered.connect(lambda: self.download_folder(full_path))
                menu.addAction(open_vscode)
                menu.addAction(download_folder)
                menu.addSeparator()
            else:
                # File actions
                download = QAction('📥 Download', self)
                download.triggered.connect(lambda: self.download_file(full_path))
                menu.addAction(download)
                
                # Add edit option for programming files
                if self.is_programming_file(full_path):
                    edit = QAction('✏️ Edit File', self)
                    edit.triggered.connect(lambda: self.edit_file(full_path))
                    menu.addAction(edit)
            
            delete = QAction('🗑️ Delete', self)
            delete.triggered.connect(lambda: self.delete_item(item))
            rename = QAction('✏️ Rename', self)
            rename.triggered.connect(lambda: self.rename_item(item))
            menu.addAction(delete)
            menu.addAction(rename)
        
        menu.exec_(self.file_tree.viewport().mapToGlobal(pos))
    
    def download_folder(self, remote_path):
        """Download entire folder"""
        folder_name = os.path.basename(remote_path)
        download_dir = QFileDialog.getExistingDirectory(self, 'Select Download Directory')
        if download_dir:
            local_path = os.path.join(download_dir, folder_name)
            self.status_bar.showMessage(f'Downloading folder: {folder_name}...')
            success, msg = self.ssh.download_folder(remote_path, local_path)
            if success:
                QMessageBox.information(self, 'Success', f'Folder downloaded to: {local_path}')
                self.status_bar.showMessage(msg, 5000)
            else:
                QMessageBox.critical(self, 'Error', msg)
    
    def delete_selected_items(self, selected_files):
        """Delete multiple selected items"""
        if not selected_files:
            return
        
        reply = QMessageBox.question(self, 'Confirm Delete', 
                                   f'Delete {len(selected_files)} selected file(s)?',
                                   QMessageBox.Yes | QMessageBox.No)
        
        if reply == QMessageBox.Yes:
            success_count = 0
            fail_count = 0
            for file_info in selected_files:
                success, msg = self.ssh.delete_item(file_info['path'])
                if success:
                    success_count += 1
                else:
                    fail_count += 1
            
            if fail_count == 0:
                QMessageBox.information(self, 'Success', f'Successfully deleted {success_count} file(s)')
            else:
                QMessageBox.warning(self, 'Partial Success', 
                                  f'Deleted {success_count} files, failed to delete {fail_count} files')
            
            self.load_files()
    
    def is_programming_file(self, filename):
        """Check if file is a programming/source code file"""
        programming_extensions = {
            '.py', '.js', '.jsx', '.ts', '.tsx', '.html', '.htm', '.css', '.scss', '.sass',
            '.java', '.c', '.cpp', '.cc', '.cxx', '.h', '.hpp', '.cs', '.php', '.rb', '.go',
            '.rs', '.swift', '.kt', '.kts', '.sql', '.sh', '.bash', '.zsh', '.fish', '.ps1',
            '.json', '.xml', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.md', '.markdown',
            '.txt', '.log', '.vue', '.svelte', '.lua', '.pl', '.pm', '.ex', '.exs', '.fs',
            '.fsx', '.dart', '.r', '.m', '.mm', '.groovy', '.scala', '.clj', '.cljs', '.erl',
            '.hs', '.nim', '.zig', '.v', '.cr', '.ml', '.mli', '.vb', '.ahk', '.au3'
        }
        ext = os.path.splitext(filename)[1].lower()
        return ext in programming_extensions
    
    def get_file_icon(self, filename, is_dir):
        """Get appropriate icon based on file type"""
        if is_dir:
            return "📁"
        
        ext = os.path.splitext(filename)[1].lower()
        icon_map = {
            '.py': '🐍', '.js': '📜', '.html': '🌐', '.css': '🎨',
            '.json': '📋', '.md': '📝', '.txt': '📄', '.jpg': '🖼️',
            '.png': '🖼️', '.pdf': '📕', '.zip': '📦', '.tar': '📦',
            '.gz': '📦', '.exe': '⚙️', '.sh': '🐚', '.java': '☕',
            '.cpp': '⚙️', '.c': '⚙️', '.php': '🐘', '.rb': '💎'
        }
        return icon_map.get(ext, "📄")
    
    def edit_file(self, remote_path):
        """Open file for editing based on user settings"""
        # Check if we should use default behavior
        default_editor = self.settings.get('default_editor', 'ask')
        
        if default_editor == 'ask':
            # Show choice dialog
            msg = QMessageBox()
            msg.setWindowTitle('Open File')
            msg.setText(f'How would you like to open:\n{os.path.basename(remote_path)}?')
            msg.setIcon(QMessageBox.Question)
            
            download_btn = msg.addButton('📥 Download Only', QMessageBox.ActionRole)
            vscode_btn = msg.addButton('📝 Open in VS Code', QMessageBox.ActionRole)
            editor_btn = msg.addButton('✏️ Built-in Editor', QMessageBox.ActionRole)
            cancel_btn = msg.addButton('Cancel', QMessageBox.RejectRole)
            
            msg.exec_()
            
            clicked_btn = msg.clickedButton()
            
            if clicked_btn == download_btn:
                self.download_file(remote_path)
            elif clicked_btn == vscode_btn:
                self.open_in_vscode(remote_path)
            elif clicked_btn == editor_btn:
                self.open_in_builtin_editor(remote_path)
        elif default_editor == 'vscode':
            self.open_in_vscode(remote_path)
        elif default_editor == 'builtin':
            self.open_in_builtin_editor(remote_path)
        elif default_editor == 'download':
            self.download_file(remote_path)
    
    def open_in_vscode(self, remote_path):
        """Open file in VS Code with auto-sync"""
        content = self.ssh.read_file_content(remote_path)
        if content is None:
            QMessageBox.critical(self, 'Error', f'Failed to read file: {remote_path}')
            return
        
        dialog = FileEditDialog(remote_path, content, self.ssh, self.settings, self)
        dialog.exec_()
    
    def open_in_builtin_editor(self, remote_path):
        """Open file in built-in editor"""
        content = self.ssh.read_file_content(remote_path)
        if content is None:
            QMessageBox.critical(self, 'Error', f'Failed to read file: {remote_path}')
            return
        
        # Create a simple editor dialog without VS Code option
        dialog = QDialog(self)
        dialog.setWindowTitle(f'Editing: {os.path.basename(remote_path)}')
        dialog.setGeometry(200, 200, 800, 600)
        
        layout = QVBoxLayout()
        
        info_label = QLabel(f'Remote file: {remote_path}')
        info_label.setStyleSheet("font-weight: bold; padding: 5px; color: #ffffff;")
        
        text_edit = QTextEdit()
        text_edit.setPlainText(content)
        text_edit.setFont(QFont("Courier New", 11))
        text_edit.setStyleSheet("""
            QTextEdit {
                background-color: #1e1e1e;
                color: #d4d4d4;
                border: 1px solid #3c3c3c;
            }
        """)
        
        button_box = QDialogButtonBox()
        save_btn = QPushButton('💾 Save & Upload')
        cancel_btn = QPushButton('Cancel')
        save_btn.clicked.connect(lambda: self.save_file_content(remote_path, text_edit.toPlainText(), dialog))
        cancel_btn.clicked.connect(dialog.reject)
        button_box.addButton(save_btn, QDialogButtonBox.ActionRole)
        button_box.addButton(cancel_btn, QDialogButtonBox.RejectRole)
        
        layout.addWidget(info_label)
        layout.addWidget(text_edit)
        layout.addWidget(button_box)
        dialog.setLayout(layout)
        dialog.exec_()
    
    def save_file_content(self, remote_path, content, dialog):
        """Save file content to server"""
        success, msg = self.ssh.write_file_content(remote_path, content)
        if success:
            QMessageBox.information(self, 'Success', msg)
            dialog.accept()
        else:
            QMessageBox.critical(self, 'Error', msg)
    
    def load_files(self):
        self.file_tree.clear()
        files = self.ssh.list_directory(self.current_path)
        for file_info in files:
            icon = self.get_file_icon(file_info['name'], file_info['is_dir'])
            item = QTreeWidgetItem()
            if file_info['is_dir']:
                item.setText(0, f"{icon} {file_info['name']}")
                item.setForeground(0, QColor(100, 200, 255))  # Blue for directories
            else:
                size = file_info['size']
                if size < 1024:
                    size_str = f"{size} B"
                elif size < 1024*1024:
                    size_str = f"{size/1024:.1f} KB"
                else:
                    size_str = f"{size/(1024*1024):.1f} MB"
                item.setText(1, size_str)
                
                # Highlight programming files
                if self.is_programming_file(file_info['name']):
                    item.setText(0, f"{icon} {file_info['name']}")
                    item.setForeground(0, QColor(200, 200, 100))  # Yellow-ish for code files
                else:
                    item.setText(0, f"{icon} {file_info['name']}")
                    item.setForeground(0, QColor(200, 200, 200))  # Light gray for others
                    
            item.setText(2, file_info['mtime'].strftime('%Y-%m-%d %H:%M:%S'))
            item.setText(3, file_info['permissions'])
            full_path = f"{self.current_path}/{file_info['name']}".replace('//', '/')
            item.setData(0, Qt.UserRole, full_path)
            item.setData(1, Qt.UserRole, file_info['is_dir'])
            self.file_tree.addTopLevelItem(item)
        self.path_edit.setText(self.current_path)
        self.status_bar.showMessage(f'Loaded {len(files)} items')
    
    def on_item_double_click(self, item, col):
        full_path = item.data(0, Qt.UserRole)
        is_dir = item.data(1, Qt.UserRole)
        if is_dir:
            self.current_path = full_path
            self.load_files()
        else:
            # For files, check if it's a programming file
            filename = os.path.basename(full_path)
            if self.is_programming_file(filename):
                self.edit_file(full_path)
            else:
                # For non-programming files, just download
                self.download_file(full_path)
    
    def go_up(self):
        if self.current_path != '/':
            self.current_path = '/'.join(self.current_path.split('/')[:-1]) or '/'
            self.load_files()
    
    def go_home(self):
        self.current_path = '/home/'
        self.load_files()
    
    def navigate_to_path(self):
        new_path = self.path_edit.text()
        if new_path:
            self.current_path = new_path
            self.load_files()
    
    def download_file(self, remote_path):
        local_path, _ = QFileDialog.getSaveFileName(self, 'Save File', os.path.basename(remote_path))
        if local_path:
            success, msg = self.ssh.download_file(remote_path, local_path)
            if success:
                QMessageBox.information(self, 'Success', msg)
                self.status_bar.showMessage(msg)
            else:
                QMessageBox.critical(self, 'Error', msg)
    
    def upload_file(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Upload Files')
        for local_path in paths:
            remote_path = f"{self.current_path}/{os.path.basename(local_path)}".replace('//', '/')
            success, msg = self.ssh.upload_file(local_path, remote_path)
            if not success:
                QMessageBox.critical(self, 'Error', msg)
        self.load_files()
    
    def create_new_directory(self):
        name, ok = QInputDialog.getText(self, 'New Directory', 'Name:')
        if ok and name:
            remote_path = f"{self.current_path}/{name}".replace('//', '/')
            success, msg = self.ssh.create_directory(remote_path)
            if success:
                self.load_files()
            else:
                QMessageBox.critical(self, 'Error', msg)
    
    def delete_item(self, item):
        full_path = item.data(0, Qt.UserRole)
        is_dir = item.data(1, Qt.UserRole)
        reply = QMessageBox.question(self, 'Confirm Delete', f'Delete {full_path}?', QMessageBox.Yes|QMessageBox.No)
        if reply == QMessageBox.Yes:
            success, msg = self.ssh.delete_item(full_path)
            if success:
                self.load_files()
            else:
                QMessageBox.critical(self, 'Error', msg)
    
    def rename_item(self, item):
        old = item.data(0, Qt.UserRole)
        new_name, ok = QInputDialog.getText(self, 'Rename', 'New name:', text=os.path.basename(old))
        if ok and new_name:
            new_path = f"{os.path.dirname(old)}/{new_name}".replace('//', '/')
            success, msg = self.ssh.rename_item(old, new_path)
            if success:
                self.load_files()
            else:
                QMessageBox.critical(self, 'Error', msg)
    
    def start_ssh_terminal(self):
        self.ssh_thread = SSHThread(self.ssh)
        self.terminal_widget.set_ssh_thread(self.ssh_thread)
        self.ssh_thread.start()
    
    def closeEvent(self, event):
        # Stop all sync threads
        for local_path, thread in self.sync_threads.items():
            if thread.isRunning():
                thread.stop()
                thread.wait()
            # Clean up temp directories
            try:
                shutil.rmtree(local_path, ignore_errors=True)
                shutil.rmtree(os.path.dirname(local_path), ignore_errors=True)
            except:
                pass
        
        if self.download_thread and self.download_thread.isRunning():
            self.download_thread.cancel()
            self.download_thread.wait()
        if hasattr(self, 'ssh_thread') and self.ssh_thread:
            self.ssh_thread.stop()
            self.ssh_thread.wait()
        self.ssh.disconnect()
        event.accept()

def main():
    app = QApplication(sys.argv)
    app.setFont(QFont('Segoe UI', 10))
    dialog = ConnectionDialog()
    dialog.show()
    sys.exit(app.exec_())

if __name__ == '__main__':
    main()

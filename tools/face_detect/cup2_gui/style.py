"""Shared visual language from the original CUP2 workbench."""
STYLE_TEMPLATE = """
QMainWindow, QScrollArea, QScrollArea > QWidget > QWidget { background: #0b1015; color: #dce5ea; }
QWidget { font-size: 10pt; color: #dce5ea; }
QScrollArea#resultPanel, QScrollArea#resultPanel > QWidget > QWidget { background: #0b1015; border: none; }
QLabel { color: #dce5ea; }
QGroupBox { border: 1px solid #40515b; margin-top: 12px; padding: 12px; color: #f3c969; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
QLabel#title { color: #f3c969; font-size: 18pt; font-weight: 700; letter-spacing: 1px; }
QLabel#connection { color: #80d6a7; font-weight: 700; }
QLabel#streamInfo { background: #15232b; border: 1px solid #40515b; color: #f3c969; padding: 8px; font-weight: 700; }
QLabel#rateInfo { color: #9fc3cf; padding: 4px; }
QLabel#fieldHint { color: #9fc3cf; }
QPushButton { background: #234653; border: 1px solid #5d8793; border-radius: 3px; padding: 7px 12px; color: #ffffff; font-weight: 600; }
QPushButton:hover { background: #2f6273; border-color: #f3c969; }
QPushButton#secondaryButton { background: #1b2a31; color: #c9d8dd; padding: 5px 8px; }
QPushButton#iconButton { padding: 0; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px; }
QPushButton:disabled { background: #182126; color: #687a82; border-color: #2b3942; }
QMessageBox { background-color: #111a21; }
QMessageBox QLabel { color: #f1f6f7; background-color: transparent; }
QMessageBox QPushButton { min-width: 72px; }
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit, QPlainTextEdit, QListWidget, QTableWidget { background: #111a21; border: 1px solid #58717b; color: #f1f6f7; padding: 5px; selection-background-color: #2f6273; selection-color: #ffffff; }
QComboBox QAbstractItemView { background: #15232b; color: #f1f6f7; selection-background-color: #2f6273; selection-color: #ffffff; border: 1px solid #58717b; }
QComboBox::drop-down { width: 24px; border-left: 1px solid #58717b; }
QTabWidget::pane { background: #0b1015; border: 1px solid #40515b; top: -1px; }
QTabBar::tab { background: #15232b; border: 1px solid #40515b; color: #9fc3cf; padding: 7px 16px; min-width: 76px; }
QTabBar::tab:hover { background: #1b2f39; color: #f1f6f7; }
QTabBar::tab:selected { background: #234653; border-color: #5d8793; color: #f3c969; font-weight: 600; }
QTabBar::tab:disabled { background: #111a21; color: #687a82; }
QTableWidget { gridline-color: #40515b; alternate-background-color: #15232b; }
QTableWidget::item { color: #f1f6f7; padding: 4px; }
QTableWidget::item:selected { background: #2f6273; color: #ffffff; }
QHeaderView::section { background: #1b2a31; color: #f3c969; border: 1px solid #40515b; padding: 5px; font-weight: 600; }
QTableCornerButton::section { background: #1b2a31; border: 1px solid #40515b; }
QPlainTextEdit { font-size: 9pt; }
QStatusBar { color: #f3c969; background: #111a21; }
QLabel#noticeHeading { color: #b6c5cf; font-weight: 600; padding: 2px; }
QFrame#businessNotice { border: 1px solid #40515b; border-radius: 4px; }
QFrame#businessNotice QLabel { background: transparent; border: none; font-size: 13pt; font-weight: 600; }
QFrame#businessNotice[tone="idle"] { background: #152029; }
QFrame#businessNotice[tone="idle"] QLabel { color: #8ea0ad; font-size: 10pt; font-weight: 400; }
QFrame#businessNotice[tone="neutral"] { background: #e4ebf2; border-color: #bac9d7; }
QFrame#businessNotice[tone="neutral"] QLabel { color: #172331; }
QFrame#businessNotice[tone="warning"] { background: #d5b65b; border-color: #e8c86e; }
QFrame#businessNotice[tone="warning"] QLabel { color: #241b08; }
QFrame#businessNotice[tone="registered"] { background: #3e64aa; border-color: #7397da; }
QFrame#businessNotice[tone="registered"] QLabel { color: #ffffff; }
QFrame#businessNotice[tone="danger"] { background: #b63c40; border-color: #df7578; }
QFrame#businessNotice[tone="danger"] QLabel { color: #ffffff; }
QFrame#businessNotice[tone="success"] { background: #267044; border-color: #63a67f; }
QFrame#businessNotice[tone="success"] QLabel { color: #ffffff; }
"""

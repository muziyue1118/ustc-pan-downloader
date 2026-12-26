"""Small line icons and the native Qt stylesheet."""
from functools import lru_cache
from PySide6.QtCore import Qt, QByteArray, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QPushButton, QLabel

GLYPHS={
 'app': '''<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#3387ff"/><stop offset="1" stop-color="#1e47cd"/></linearGradient></defs><rect width="24" height="24" rx="6" fill="url(#g)" stroke="none"/><g stroke="white" stroke-width="1.65"><path d="M7 15.5C2 15.5 2.5 8.7 7 8.7a5.35 5.35 0 0 1 10.3.6C22 9.7 22 15.5 17.5 15.5"/><path d="M12 10.4v9m-3.4-3.2 3.4 3.3 3.4-3.3"/></g>''',
 'folder': '<path fill="#e49a21" stroke="none" d="M1 6a2.4 2.4 0 0 1 2.4-2.4h5l2.5 2.5h9.7A2.4 2.4 0 0 1 23 8.5V17H1Z"/><rect fill="#ffca58" stroke="none" x="1" y="8" width="22" height="12.5" rx="2.2"/>',
 'doc': '<path d="M5 2.5h9l5 5v14H5zM14 3v5h5M8.5 12h7m-7 4H14"/>',
 'library': '<rect x="2.5" y="4" width="19" height="16" rx="3"/><path d="M3 10h18M7 7h1M7 15h3"/>',
 'refresh': '<path d="M20.6 10a8.7 8.7 0 0 0-14.9-4L3 9m0-6v6h6m-5.6 5A8.7 8.7 0 0 0 18.3 18l2.7-3m0 6v-6h-6"/>',
 'search': '<circle cx="10" cy="10" r="6.9"/><path d="m15.3 15.3 5 5"/>',
 'back': '<path d="M20 12H4m6.5-6.5L4 12l6.5 6.5"/>',
 'down': '<path d="M12 2.5v12m-5-5 5 5 5-5M3 15v4a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-4"/>',
 'list': '<path d="M9 5h12M9 12h12M9 19h12M3 5h1m-1 7h1m-1 7h1"/>',
 'lock': '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/>',
 'dir': '<path d="M2 18V6q0-2 2-2h5l3 3h7q2 0 2 2v1H6L3 20h15q2 0 2.5-2l2-8H9"/>',
 'check': '<circle cx="12" cy="12" r="9.4"/><path d="m7.5 12 3 3.1 6-6.3"/>',
 'info': '<circle cx="12" cy="12" r="9.2"/><path d="M12 16.5V11m0-4v.3"/>',
 'time': '<path d="M3.3 11A8.8 8.8 0 1 1 5 17.5M3 5v6h6M12 7v5l3 2"/>',
 'home':'<path d="m2 11 10-8 10 8m-17-2v12h5v-7h4v7h5V9"/>',
 'user':'<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
 'warn':'<path d="M10 4Q12 1 14 4L22 19Q23 21 20 21H4Q1 21 2 19ZM12 9v5m0 3v.2"/>',
 'cross':'<path d="M6 6l12 12m0-12L6 18"/>',
 'tick':'<path d="m4 12 5 5L20 6"/>',
}
@lru_cache(maxsize=90)
def icon(key,color='#60718b'):
    svg=f'<svg width="24" height="24" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" fill="none" stroke="{color}" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8">{GLYPHS[key]}</svg>'
    renderer=QSvgRenderer(QByteArray(svg.encode()))
    ico=QIcon()
    for px in ([16,20,24,32,40,48,64,128,256] if key=='app' else [16,18,20,22,24,32,36,40,44,48]):
        pix=QPixmap(px,px)
        pix.fill(Qt.transparent)
        p=QPainter(pix)
        renderer.render(p)
        p.end()
        ico.addPixmap(pix)
    return ico

def button(text='',kind='',glyph='',tip=''):
    b=QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    if kind:b.setObjectName(kind)
    if glyph:b.setIcon(icon(glyph,{'primary':'white','link':'#245ee5'}.get(kind,'#536781')))
    if tip:b.setToolTip(tip)
    b.setAutoDefault(False)
    return b
def label(text='',kind=''):
    l=QLabel(text)
    l.setTextFormat(Qt.PlainText)
    if kind:l.setObjectName(kind)
    return l

STYLE="""
QWidget {color:#1b2a41; font-family:"Microsoft YaHei UI","Microsoft YaHei","Segoe UI"; font-size:13px; }
QMainWindow, QDialog, QMessageBox, QWidget#sheet {background:white}
QToolTip {background:#192740;color:white;border:0;padding:5px;}
QWidget#side {background:#f4f7fc;border-right:1px solid #e3eaf3}
QFrame#top {background:white;border-bottom:1px solid #e2e8f1}
QFrame#bottom {background:#fafcff;border-top:1px solid #dfe7f1}
QFrame#notice {background:#eff5ff;border:1px solid #dae8ff;border-radius:8px;}
QFrame#thin {background:#e3e9f2;max-height:1px;}
QLabel {background:transparent;border:none;}
QLabel#title {font-size:18px;font-weight:700; color:#152744}
QLabel#section {font-size:15px;font-weight:700}
QLabel#muted {color:#65748a;font-size:12px}
QLabel#sub {color:#53647e}
QLabel#blue {color:#1d5cde;font-weight:600}
QLabel#badge {background:#e9f7f1;color:#127851;padding:4px 10px;border-radius:10px;font-size:12px}
QLabel#big {font-size:23px;font-weight:700}
QPushButton {border:1px solid #d4deec;border-radius:7px;background:white;padding:6px 13px;min-height:18px;color:#314561;}
QPushButton:hover {border-color:#a8bde1;background:#f3f7fe}
QPushButton:pressed {background:#e6eeff}
QPushButton:disabled {background:#f4f6fa;color:#9aaac1;border-color:#e4eaf2}
QPushButton#primary {color:white; background:#2563e5; border:1px solid #2563e5;font-weight:600;padding:8px 18px;}
QPushButton#primary:hover {background:#174ec2;}
QPushButton#primary:disabled {background:#a2bcef;border-color:#a2bcef;}
QPushButton#link, QPushButton#flat {border:none;background:transparent;padding:5px 7px;}
QPushButton#link {color:#215bdd}
QPushButton#link:hover, QPushButton#flat:hover {background:#e8f0ff}
QPushButton#flat:disabled,QPushButton#link:disabled {color:#98a7bb}
QLineEdit, QTextEdit, QPlainTextEdit {border:1px solid #d8e1ed;border-radius:7px;background:white;padding:6px 9px;selection-background-color:#cddfff;selection-color:#13223a;}
QLineEdit:focus {border-color:#7299f1;}
QTableView {border:none;background:white;outline:none;selection-background-color:#eaf2ff;selection-color:#152744;gridline-color:#eef2f7}
QTableView::item {padding-left:5px;padding-right:5px;border-bottom:1px solid #f0f3f8}
QTableView::item:hover {background:#f5f9ff;}
QHeaderView {border:0;background:#f4f7fc}
QHeaderView::section {background:#f4f7fc;color:#667993;border:0;padding-left:10px;padding-right:8px;font-size:12px;font-weight:500;height:34px}
QListView#libraries {border:0;background:transparent;outline:0;}
QProgressBar {background:#e4ebf5; border-radius:5px; border:0;height:10px; text-align:center}
QProgressBar::chunk {background:#2563eb; border-radius:5px}
QScrollBar:vertical {background:transparent; width:10px;margin:0;}
QScrollBar::handle:vertical {min-height:24px;background:#cbd6e6;border-radius:4px;margin:1px}
QScrollBar::handle:vertical:hover {background:#a8b8ce}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:none;}
QCheckBox {spacing:6px}
QCheckBox::indicator {width:16px;height:16px;}
"""

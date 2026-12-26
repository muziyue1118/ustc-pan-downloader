"""科大云盘下载工具 · Windows desktop entry point."""
import sys, os, json, time, hashlib, threading, re
from datetime import datetime
from html import escape
from pathlib import Path
from PySide6.QtCore import (Qt, QAbstractTableModel, QModelIndex, QSize, QRect, QTimer, QUrl,
                             QObject, Signal, Slot, QStandardPaths, QSaveFile, QIODevice, QLockFile)
from PySide6.QtGui import (QPainter, QFont, QColor, QDesktopServices, QShortcut, QKeySequence,
                           QFontMetrics, QGuiApplication, QPalette)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QListWidget, QListWidgetItem, QTableView, QHeaderView, QStyledItemDelegate, QAbstractItemView,
    QStyle, QLineEdit, QMessageBox, QCheckBox, QDialog, QPlainTextEdit, QProgressBar, QFileDialog,
    QStackedWidget, QSizePolicy, QMenu, QStyleOptionButton, QDialogButtonBox, QLabel)
from models import Problem, Cancelled, LoginRequired, Repo
from cloud import Cloud
import engine
from review import Review
from visual import STYLE, icon, button, label
from watch import Manager, listen, raise_existing, contains_program, overlaps

ALIGN=Qt.AlignVCenter | Qt.AlignLeft
HOME=Path(os.environ.get('LOCALAPPDATA',Path.home()))/'USTCDownloader'
def amount(n):
    for unit in ('B','KB','MB','GB','TB'):
        if n<1000 or unit=='TB':return (f'{n:.0f}' if unit=='B' else f'{n:.2f}'.rstrip('0').rstrip('.'))+' '+unit
        n/=1000

def stamp(t):
    try:return datetime.fromtimestamp(t).strftime('%Y-%m-%d  %H:%M') if t else '—'
    except (ValueError,OSError,OverflowError):return '—'

def layout(parent,vertical=True,pad=(0,0,0,0),spacing=8):
    l=(QVBoxLayout if vertical else QHBoxLayout)(parent) if parent else (QVBoxLayout if vertical else QHBoxLayout)()
    l.setContentsMargins(*pad);l.setSpacing(spacing)
    return l

def box(name,vertical=True,pad=(0,0,0,0),spacing=8):
    w=QFrame();w.setObjectName(name)
    return w,layout(w,vertical,pad,spacing)

def row(parent,space=8):
    r=layout(None,False,spacing=space)
    parent.addLayout(r);return r

def search(hint):
    e=QLineEdit();e.setPlaceholderText(hint);e.setClearButtonEnabled(True)
    e.addAction(icon('search','#8494ac'),QLineEdit.LeadingPosition)
    e.setMinimumHeight(21)
    return e

def showfolder(path):
    path=Path(path)
    while not path.is_dir() and path.parent!=path:path=path.parent
    if path.is_dir():QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

def sanitize(name):
    text=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',name).strip().strip('.')[:105].rstrip(' .') or '资料库'
    return '_'+text if os.path.isreserved(text) else text

def protect(msg):
    if isinstance(msg,Problem):return str(msg) or '操作已取消。'
    if isinstance(msg,OSError) and not hasattr(msg,'request'):
        return '本地操作失败，请检查文件权限及磁盘空间。'+(' ('+str(msg.winerror)+')' if getattr(msg,'winerror',None) else '')
    return '操作未能完成，请刷新后重试。错误类型：'+type(msg).__name__

def alert(p,title,text,question=False):
    m=QMessageBox(p);m.setWindowTitle(title);m.setTextFormat(Qt.PlainText)
    m.setText(text);m.setIcon(QMessageBox.Question if question else QMessageBox.Information)
    if question:
        yes=m.addButton('继续',QMessageBox.AcceptRole)
        m.addButton('取消',QMessageBox.RejectRole)
        m.exec();return m.clickedButton()==yes
    m.addButton('知道了',QMessageBox.AcceptRole);m.exec()

def account_id(account):
    return hashlib.sha256(account.encode('utf8')).hexdigest()[:32]

class Settings:
    """Local paths and pending selections only. Login credentials belong to the official client."""
    def __init__(self,account):
        self.file=HOME/(account_id(account)+'.json')
        try:
            cfg=json.loads(self.file.read_bytes())
            if not isinstance(cfg,dict):cfg={}
        except (OSError,ValueError):cfg={}
        self.roots=cfg.get('roots',{})
        self.pending=cfg.get('pending',{})
        self.last=cfg.get('last','')
    def root(self,repo):
        if repo.id in self.roots:return self.roots[repo.id]
        folder=Path(QStandardPaths.writableLocation(QStandardPaths.DownloadLocation))/'科大云盘下载'
        suffix=hashlib.sha256((self.file.stem+repo.id).encode()).hexdigest()[:7]
        return str(folder/(sanitize(repo.name)+'_'+suffix))
    def save(self):
        text=json.dumps(dict(roots=self.roots,pending=self.pending,last=self.last),ensure_ascii=False,indent=2).encode('utf8')
        f=QSaveFile(str(self.file))
        if not f.open(QIODevice.WriteOnly) or f.write(text)!=len(text) or not f.commit():
            raise Problem('无法保存目录及任务记录，请检查本机用户目录是否可写。')

class LibraryDelegate(QStyledItemDelegate):
    def sizeHint(self,*a):return QSize(216,62)
    def paint(self,p,opt,index):
        repo=index.data(Qt.UserRole)
        chosen=bool(opt.state & QStyle.State_Selected)
        p.save();p.setRenderHint(QPainter.Antialiasing);r=opt.rect.adjusted(0,1,-1,-2)
        p.setPen(Qt.NoPen)
        if chosen or opt.state & QStyle.State_MouseOver:
            p.setBrush(QColor('#dfeaff' if chosen else '#eaf0fa'));p.drawRoundedRect(r,8,8)
        ic='lock' if repo.encrypted else 'library'
        icon(ic,'#235fd7' if chosen else '#6a819d').paint(p,r.x()+12,r.y()+17,22,22)
        font=QFont(opt.font);font.setPixelSize(13);font.setBold(chosen)
        p.setFont(font);p.setPen(QColor('#164fba' if chosen else '#20324b'))
        t=QFontMetrics(font).elidedText(repo.name,Qt.ElideRight,r.width()-54)
        p.drawText(r.adjusted(44,7,-6,-28),ALIGN,t)
        font.setPixelSize(12);font.setBold(False);p.setFont(font);p.setPen(QColor('#607797'))
        p.drawText(r.adjusted(44,29,-4,-6),ALIGN,('加密 · ' if repo.encrypted else '')+amount(repo.size))
        p.restore()

class Directory(QAbstractTableModel):
    toggled=Signal()
    def __init__(self,parent):
        super().__init__(parent)
        self.all=[];self.rows=[];self.picks=set()
        self.column=1;self.order=Qt.AscendingOrder;self.query=''
    def set_items(self,entries):
        self.all=entries;self.filter('')
    def filter(self,q):
        self.query=q.strip().casefold()
        self.beginResetModel()
        self.rows=[x for x in self.all if self.query in x.path.rsplit('/',1)[-1].casefold()]
        self._sort();self.endResetModel()
    def _sort(self):
        col=self.column
        self.rows.sort(key=lambda x:x.size if col==2 else x.mtime if col==3 else x.path.casefold(),
                       reverse=self.order==Qt.DescendingOrder)
        self.rows.sort(key=lambda x:not x.is_dir)
    def sort(self,col,order):
        if col<=0:return
        self.column=col;self.order=order
        self.layoutAboutToBeChanged.emit();self._sort();self.layoutChanged.emit()
    def rowCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def columnCount(self,parent=QModelIndex()):return 4
    def headerData(self,s,o,role=Qt.DisplayRole):
        if o==Qt.Horizontal:
            if role==Qt.DisplayRole:return ('','名称','大小','修改时间')[s]
            if role==Qt.TextAlignmentRole:return ALIGN
    def covered(self,path):
        parent=path.rpartition('/')[0]
        while parent:
            if parent in self.picks:return True
            parent=parent.rpartition('/')[0]
        return False
    def data(self,index,role=Qt.DisplayRole):
        if not index.isValid() or index.row()>=len(self.rows):return
        e=self.rows[index.row()];c=index.column()
        if role==Qt.DisplayRole:
            if c==1:return e.path.rsplit('/',1)[-1]
            if c==2:return '—' if e.is_dir else amount(e.size)
            if c==3:return stamp(e.mtime)
        elif role==Qt.DecorationRole and c==1:
            return icon('folder') if e.is_dir else icon('doc','#5982bf')
        elif role==Qt.ForegroundRole and c>1:return QColor('#667890')
        elif role==Qt.ToolTipRole:
            return escape(e.path)+('  ·  已随上级文件夹选中' if self.covered(e.path) else '')
        elif role==Qt.CheckStateRole and c==0:
            return Qt.Checked if e.path in self.picks or self.covered(e.path) else Qt.Unchecked
    def repaint(self):
        if self.rows:self.dataChanged.emit(self.index(0,0),self.index(len(self.rows)-1,0))
        self.toggled.emit()
    def choose(self,entries,on):
        keys={e.path for e in entries if not self.covered(e.path)}
        if on:
            self.picks.update(keys)
            self.picks={k for k in self.picks if not self.covered(k)}
        else:self.picks.difference_update(keys)
        self.repaint()

class Tick(QStyledItemDelegate):
    def paint(self,p,opt,idx):
        p.save()
        if opt.state & QStyle.State_Selected:p.fillRect(opt.rect,QColor('#eaf2ff'))
        p.setRenderHint(QPainter.Antialiasing)
        checked=idx.data(Qt.CheckStateRole)==Qt.Checked
        r=QRect(0,0,16,16);r.moveCenter(opt.rect.center())
        p.setBrush(QColor('#2869ea' if checked else '#ffffff'))
        p.setPen(QColor('#2869ea' if checked else '#afbdd2'))
        p.drawRoundedRect(r,4,4)
        if checked:icon('tick','white').paint(p,r)
        p.restore()

class Bridge(QObject):
    finished=Signal(object,object)
    progress=Signal(str,int,int,object,object,object)

class Summary(QDialog):
    def __init__(self,result,plan,parent):
        super().__init__(parent)
        self.setMinimumWidth(550);self.setWindowTitle('下载结果')
        outer=layout(self,True,(26,24,26,22),16);r=row(outer)
        issues=result.changed or result.failed or result.cancelled
        pic=label();pic.setPixmap(icon('warn' if issues else 'check','#d28a20' if issues else '#149773').pixmap(30,30))
        r.addWidget(pic)
        title='任务已暂停' if result.cancelled else ('部分项目需要处理' if issues else '下载完成' if result.written else '核对完成')
        r.addWidget(label(title,'title'));r.addStretch()
        outer.addWidget(label(f'下载并校验 {result.verified:,} 个文件     内容相同 {result.same:,} 个     手动跳过 {result.skipped:,} 个','sub'))
        outer.addWidget(label(f'网络接收 {amount(result.received)}     另存 {len(result.copies):,} 个     失败 {len(result.failed):,} 项','sub'))
        dest=label('资料库目录  '+plan.root,'muted');dest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        dest.setWordWrap(True);outer.addWidget(dest)
        if issues or result.copies:
            lines=[]
            if result.changed:lines.append('下载期间云端版本发生变化，请重新核对。')
            if result.cancelled:lines.append('完成的文件已保留。可从“待继续”重新核对并继续。')
            lines.extend(f'未完成  {p}  ·  {err}' for p,err in result.failed.items())
            lines.extend(f'另存  {p}  →  {out}' for p,out in result.copies.items())
            detail=QPlainTextEdit();detail.setReadOnly(True);detail.setPlainText('\n'.join(lines));detail.setMinimumHeight(140)
            outer.addWidget(detail);self.resize(680,400)
        r=row(outer);b=button('打开目录','', 'dir');b.clicked.connect(lambda:showfolder(plan.root));r.addWidget(b)
        r.addStretch();end=button('关闭' if issues else '完成','' if issues else 'primary');end.clicked.connect(self.reject);r.addWidget(end)
        if issues:
            retry=button('重新核对并重试','primary');retry.clicked.connect(self.accept);r.addWidget(retry)

class Window(QMainWindow):
    def __init__(self,autostart=True,*,tray=True):
        super().__init__()
        self.setWindowTitle("科大云盘下载工具")
        self.setWindowIcon(icon('app'))
        self.resize(1100,782);self.setMinimumSize(865,586)
        self.cloud=self.cfg=self.repo=None
        self.repos=[];self.folder='';self.root='';self.loaded=False
        self.busy='';self.aborting=False;self.closing=False;self.active_id=None
        self.prompt_close=False;self.deferred=None
        self.bridge=Bridge(self);self.bridge.finished.connect(self.finished,Qt.QueuedConnection)
        self.bridge.progress.connect(self.progress,Qt.QueuedConnection)
        self.sheet=QWidget();self.sheet.setObjectName('sheet');self.setCentralWidget(self.sheet)
        outside=layout(self.sheet,spacing=0)
        top,t=box('top',False,(21,12,20,12),11);outside.addWidget(top)
        mark=label();mark.setPixmap(icon('app').pixmap(34,34));t.addWidget(mark)
        t.addWidget(label('科大云盘下载工具','title'))
        t.addStretch()
        self.tasks=button('待继续','link','time','恢复上次中断或未完成的任务')
        self.tasks.clicked.connect(self.resume_menu);self.tasks.hide();t.addWidget(self.tasks)
        self.account=label('正在连接…','sub');self.account.setContentsMargins(9,0,9,0);t.addWidget(self.account)
        self.connect_btn=button('刷新账号','flat','refresh','重新读取科大云盘客户端的登录状态')
        self.connect_btn.clicked.connect(self.login);t.addWidget(self.connect_btn)
        body=row(outside,0)
        side,l=box('side',True,(12,20,12,14),10);self.side=side;body.addWidget(side)
        side.setFixedWidth(244)
        h=row(l);h.addSpacing(5);h.addWidget(label('资料库','section'));h.addStretch()
        self.lib_count=label('','muted');h.addWidget(self.lib_count);h.addSpacing(5)
        self.lib_search=search('搜索资料库');l.addWidget(self.lib_search)
        self.libs=QListWidget();self.libs.setObjectName('libraries')
        self.libs.setItemDelegate(LibraryDelegate(self.libs));self.libs.setMouseTracking(True)
        self.libs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.libs.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.libs.currentItemChanged.connect(self.pick_repo)
        self.lib_search.textChanged.connect(self.filter_repos)
        l.addWidget(self.libs,1)
        self.help_btn=button('使用说明','flat','info');self.help_btn.clicked.connect(self.help)
        bottom=row(l);bottom.addWidget(self.help_btn);bottom.addStretch();bottom.addWidget(label('v1.1.1','muted'))
        self.body=QWidget();body.addWidget(self.body,1)
        content=layout(self.body,spacing=0)
        middle,c=box('browser',True,(22,18,22,0),12);content.addWidget(middle,1)
        self.browser=middle
        pathbar=row(c,6)
        self.up=button('','flat','back','返回上一级  Alt+←');self.up.clicked.connect(self.go_up)
        self.up.setFixedWidth(32);pathbar.addWidget(self.up)
        self.home_btn=button('','flat','home','返回资料库根目录');self.home_btn.clicked.connect(lambda:self.open_folder(''))
        pathbar.addWidget(self.home_btn)
        self.bread=label('选择资料库','section');self.bread.setMinimumWidth(100)
        self.bread.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        pathbar.addWidget(self.bread,1)
        self.refresh=button('','flat','refresh','刷新当前文件夹  F5');self.refresh.clicked.connect(self.refresh_dir)
        pathbar.addWidget(self.refresh)
        self.query=search('搜索当前目录');self.query.setFixedWidth(185);pathbar.addWidget(self.query)
        self.model=Directory(self)
        self.query.textChanged.connect(self.searched)
        self.model.toggled.connect(self.update_pick)
        self.stack=QStackedWidget()
        c.addWidget(self.stack,1)
        self.table=QTableView()
        self.table.setModel(self.model);self.table.setMouseTracking(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.anchor=None
        self.model.layoutAboutToBeChanged.connect(self.clear_anchor)
        self.model.modelAboutToBeReset.connect(self.clear_anchor)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False);self.table.verticalHeader().hide();self.table.setIconSize(QSize(21,21))
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setWordWrap(False)
        self.table.setItemDelegateForColumn(0,Tick(self.table))
        header=self.table.horizontalHeader();header.setMinimumSectionSize(30);header.setDefaultAlignment(ALIGN)
        header.setSectionResizeMode(0,QHeaderView.Fixed);header.resizeSection(0,38)
        header.setSectionResizeMode(1,QHeaderView.Stretch)
        header.resizeSection(2,108);header.resizeSection(3,161)
        self.table.setSortingEnabled(True);self.table.sortByColumn(1,Qt.AscendingOrder)
        self.table.clicked.connect(self.item_clicked);self.table.doubleClicked.connect(self.item_open)
        self.stack.addWidget(self.table)
        empty,e=box('empty',True,(16,0,16,0),12);self.stack.addWidget(empty)
        e.addStretch()
        self.empty_mark=label();self.empty_mark.setAlignment(Qt.AlignCenter);e.addWidget(self.empty_mark)
        self.empty=label('正在连接…','sub');self.empty.setAlignment(Qt.AlignCenter);self.empty.setWordWrap(True);e.addWidget(self.empty)
        self.again=button('重新连接','link','refresh');self.again.clicked.connect(self.retry)
        e.addWidget(self.again,0,Qt.AlignCenter);e.addStretch()
        self.choice=QWidget();c.addWidget(self.choice);line=layout(self.choice,False,(1,0,0,12),10)
        self.allbox=QCheckBox('全选当前列表');self.allbox.clicked.connect(self.choose_visible);line.addWidget(self.allbox)
        self.count=label('','muted');line.addWidget(self.count);line.addStretch()
        self.view_pick=button('','link');self.view_pick.clicked.connect(self.inspect_pick);line.addWidget(self.view_pick)
        self.clear_pick=button('清空','flat');self.clear_pick.clicked.connect(self.clear);line.addWidget(self.clear_pick)
        self.guide=label('双击进入文件夹，勾选可多选','muted');line.addWidget(self.guide)
        self.ctrl,d=box('bottom',True,(22,15,22,17),11);content.addWidget(self.ctrl)
        where=row(d,9)
        where.addWidget(label('资料库目录','sub'))
        self.dest=QLineEdit();self.dest.setReadOnly(True);self.dest.setMinimumHeight(20)
        where.addWidget(self.dest,1)
        self.change=button('选择目录','','dir');self.change.clicked.connect(self.change_root);where.addWidget(self.change)
        self.once=QCheckBox('仅本次');self.once.setToolTip('勾选后，所选目录只用于本次任务，仍保留库内相对路径。')
        where.addWidget(self.once)
        action=row(d);self.summary=label('','sub');self.summary.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        action.addWidget(self.summary,1)
        self.primary=button('预览下载','primary','down');self.primary.clicked.connect(self.preview);action.addWidget(self.primary)
        self.work,w=box('bottom',True,(24,20,24,18),10)
        content.addWidget(self.work);self.work.hide()
        h=row(w);self.phase=label('准备中','section');h.addWidget(self.phase);h.addStretch()
        self.speed=label('','blue');h.addWidget(self.speed);self.pause=button('暂停');self.pause.clicked.connect(self.abort);h.addWidget(self.pause)
        self.bar=QProgressBar();self.bar.setTextVisible(False);self.bar.setFixedHeight(10);w.addWidget(self.bar)
        h=row(w);self.numbers=label('','sub');self.vol=label('','muted');h.addWidget(self.numbers);h.addStretch();h.addWidget(self.vol)
        self.shortcut('Alt+Left',self.go_up)
        self.shortcut('F5',self.refresh_dir)
        self.shortcut('Space',self.toggle_rows,self.table)
        self.shortcut('Ctrl+A',lambda:self.choose_visible(True),self.table)
        self.shortcut('Return',lambda:self.item_open(self.table.currentIndex()),self.table)
        self.auto=Manager(self,HOME,t,c,tray=tray)
        self.show_blank('连接科大云盘…')
        self.controls()
        if autostart:QTimer.singleShot(0,self.login)

    def shortcut(self,key,func,target=None):
        s=QShortcut(QKeySequence(key),target or self)
        if target:s.setContext(Qt.WidgetShortcut)
        s.activated.connect(func)
    def show_blank(self,msg,again=False):
        self.stack.setCurrentIndex(1);self.empty.setText(msg)
        self.empty_mark.setPixmap(icon('warn' if again else 'folder','#e39927').pixmap(38,38))
        self.again.setText('重新连接' if not self.cloud else '重新加载')
        self.again.setVisible(again)
    def controls(self):
        free=not self.busy
        self.connect_btn.setEnabled(free);self.tasks.setEnabled(free)
        self.side.setEnabled(free);self.browser.setEnabled(free);self.ctrl.setEnabled(free and self.loaded)
        self.up.setEnabled(bool(self.folder));self.home_btn.setEnabled(bool(self.folder))
        self.query.setEnabled(self.loaded);self.refresh.setEnabled(bool(self.repo))
        self.choice.setVisible(self.loaded)
        hidden=self.hidden_repo()
        self.browser.setEnabled(free and not hidden);self.ctrl.setEnabled(free and self.loaded and not hidden)
        self.primary.setEnabled(self.loaded and not hidden and (not self.model.query or bool(self.model.picks)))
        self.auto.render()
    def help(self):
        alert(self,'使用说明',
        '1. 在科大云盘客户端登录，再点“刷新账号”。工具只读取云端，不上传或删除文件。\n\n'
        '2. 点击资料库，双击进入子目录。勾选文件或文件夹，可跨目录选择。不勾选时，预览当前目录的全部内容。搜索时请先勾选结果。\n\n'
        '3. “资料库目录”直接对应云盘的库根目录。子文件保留上级路径。勾选“仅本次”可临时换位置。\n\n'
        '4. 预览后选择覆盖、另存或跳过。下载文件会先校验再写入，相同文件自动跳过。\n\n'
        '5. 暂停后点“待继续”重新核对。已完成的文件会复用，未完成的单个文件会重新下载。\n\n'
        '6. 选中资料库后点“自动同步”。云端更新时，仅替换仍与上次同步版本一致的本地文件。冲突项会保留，点“设置”查看。云端删除不会删除本地副本。\n\n'
        '7. 同步启用后，关闭主窗口会继续在托盘运行。右键托盘图标可设置登录 Windows 时启动或退出程序。请勿同时使用官方客户端同步到同一目录。')
    def async_run(self,kind,job,done):
        if self.busy:return
        self.busy=kind;self.aborting=False;self.done=done;self.stop=threading.Event()
        long=kind in ('scan','download')
        self.ctrl.setVisible(not long);self.work.setVisible(long)
        self.controls()
        if long:
            self.pause.setEnabled(True);self.pause.setText('取消核对' if kind=='scan' else '暂停')
            self.bar.setRange(0,0);self.speed.clear();self.vol.clear()
            self.phase.setText('正在读取云端目录' if kind=='scan' else '正在准备下载')
            self.numbers.setText('正在连接科大云盘…')
            self.rates=[];self.lastphase=''
        def runner():
            try:value=job();error=None
            except Exception as e:value=None;error=e
            self.bridge.finished.emit(value,error)
        threading.Thread(target=runner,daemon=True).start()
    @Slot(object,object)
    def finished(self,value,error):
        if self.prompt_close:
            self.deferred=(value,error);return
        kind,cb=self.busy,self.done
        self.done=None;self.busy=''
        self.work.hide();self.ctrl.show();self.controls()
        if self.closing:self.close();return
        if error:
            if isinstance(error,Cancelled):return
            if kind=='scan' and isinstance(error,LoginRequired) and self.cfg:
                key,task=self.scan_task
                self.cfg.pending[key]=task
                self.persist()
            msg=protect(error)
            if kind=='login' or isinstance(error,LoginRequired):
                self.reset()
                self.account.setText('未连接');self.show_blank(msg,True)
                self.auto.reconnect=time.time()+90
                self.controls()
            elif kind=='browse':
                self.show_blank(msg,True)
            else:alert(self,'未能完成',msg)
            return
        if kind=='scan' and self.aborting:return
        cb(value)
    @Slot(str,int,int,object,object,object)
    def progress(self,phase,count,total,n,vol,received):
        if self.busy not in ('scan','download') or self.aborting:return
        if phase!=self.lastphase:
            self.lastphase=phase;self.rates=[]
        self.phase.setText(phase)
        if total or vol:
            frac=(n/vol if vol else count/total)
            self.bar.setRange(0,1000);self.bar.setValue(min(1000,int(1000*frac)))
        else:self.bar.setRange(0,0)
        unit='个目录' if '文件夹' in phase else '项'
        self.numbers.setText(f'{count:,} / {total:,} {unit}' if total else f'已处理 {count:,} 项')
        self.vol.setText((amount(n)+' / '+amount(vol)) if vol else '')
        now=time.monotonic()
        self.rates.append((now,received))
        while len(self.rates)>2 and now-self.rates[0][0]>4:self.rates.pop(0)
        dt=now-self.rates[0][0]
        self.speed.setText(amount((received-self.rates[0][1])/dt)+'/s' if received and dt>.25 else '')
    def abort(self):
        self.aborting=True;self.stop.set();self.pause.setEnabled(False)
        self.phase.setText('正在停止，请稍候…');self.speed.clear()
    def closeEvent(self,event):
        if self.busy in ('download','scan'):
            self.prompt_close=True
            quit_now=self.aborting or alert(self,'暂停并退出','停止本次操作并退出？已完成的文件会保留。',True)
            self.prompt_close=False
            if self.deferred is not None:
                value,error=self.deferred;self.deferred=None
                if quit_now:
                    self.busy='';event.accept()
                else:
                    event.ignore();QTimer.singleShot(0,lambda:self.finished(value,error))
                return
            if not quit_now:event.ignore();return
            self.closing=True;self.abort();event.ignore()
        elif self.auto.allow_tray() and not self.auto.shutting:
            event.ignore();self.auto.hide()
        else:event.accept()
    def reset(self):
        self.auto.detach()
        self.cfg=self.cloud=self.repo=None;self.repos=[]
        self.account.setToolTip('');self.account.setObjectName('sub')
        self.account.style().unpolish(self.account);self.account.style().polish(self.account)
        self.loaded=False;self.folder='';self.root=''
        self.model.picks.clear();self.model.set_items([]);self.libs.clear()
        self.lib_count.clear();self.bread.setText('选择资料库');self.dest.clear()
        self.summary.clear();self.tasks.hide();self.lib_search.clear();self.query.clear()
        self.active_id=None
    def login(self):
        if self.busy or self.auto.current:return
        if self.model.picks and not alert(self,'切换账号','刷新后需要重新勾选当前项目。已有下载任务仍会保留。',True):return
        self.reset()
        self.account.setText('正在连接…');self.account.setObjectName('sub')
        self.show_blank('正在读取科大云盘账号…')
        def job():
            cloud=Cloud()
            return cloud,cloud.repos(),Settings(cloud.account)
        self.async_run('login',job,self.logged_in)
    def logged_in(self,res):
        self.cloud,self.repos,self.cfg=res
        self.auto.attach()
        self.account.setText('●  '+self.cloud.label[:22]);self.account.setObjectName('badge')
        self.account.style().unpolish(self.account);self.account.style().polish(self.account)
        self.account.setToolTip('已连接科大云盘 · '+escape(self.cloud.label))
        self.update_tasks()
        self.libs.blockSignals(True)
        chosen=None
        self.repos.sort(key=lambda r:(r.id!=self.cfg.last,-r.mtime,r.name))
        for repo in self.repos:
            it=QListWidgetItem();it.setData(Qt.UserRole,repo)
            it.setToolTip(escape(repo.name)+'  ·  '+amount(repo.size))
            self.libs.addItem(it)
            if repo.id==self.cfg.last:chosen=it
        self.libs.blockSignals(False)
        self.filter_repos('')
        if self.repos:self.libs.setCurrentItem(chosen or self.libs.item(0))
        else:self.show_blank('当前账号没有可浏览的资料库。',True)
    def filter_repos(self,s):
        q=s.strip().casefold();count=0
        for i in range(self.libs.count()):
            it=self.libs.item(i);hit=q in it.data(Qt.UserRole).name.casefold()
            it.setHidden(not hit);count+=int(hit)
        self.lib_count.setText(f'{count} 个')
        self.controls();self.fit_text()
    def hidden_repo(self):
        current=self.libs.currentItem()
        return current is not None and current.isHidden()
    def pick_repo(self,item,prev):
        if not item or self.busy:return
        repo=item.data(Qt.UserRole)
        if self.repo==repo:return
        if self.model.picks and not alert(self,'切换资料库','切换资料库会清除当前勾选。是否继续？',True):
            self.libs.blockSignals(True);self.libs.setCurrentItem(prev);self.libs.blockSignals(False);return
        self.enter_repo(repo)
    def enter_repo(self,repo):
        self.repo=repo;self.folder='';self.model.picks.clear()
        self.once.setChecked(False);self.active_id=None
        self.use_root(self.cfg.root(repo))
        self.open_folder('')
    def go_up(self):
        if self.folder:self.open_folder(self.folder.rpartition('/')[0])
    def refresh_dir(self):
        if self.repo:self.open_folder(self.folder)
    def retry(self):
        if not self.cloud or not self.repo:self.login()
        else:self.refresh_dir()
    def open_folder(self,folder):
        if self.busy or not self.repo:return
        self.folder=folder;self.loaded=False;self.query.clear()
        self.model.set_items([]);self.update_pick()
        self.show_blank('正在获取文件列表…')
        self.async_run('browse',lambda:self.cloud.listdir(self.repo,folder),self.got_entries)
    def got_entries(self,items):
        self.loaded=True;self.model.set_items(items)
        self.show_list();self.controls()
    def show_list(self):
        if self.model.rows:
            self.stack.setCurrentIndex(0);self.table.scrollToTop()
        elif self.loaded:self.show_blank('没有匹配的文件或文件夹' if self.model.query else '这个文件夹是空的。')
        self.update_pick()
    def searched(self,text):
        self.model.filter(text);self.show_list()
    def item_clicked(self,index):
        if not index.isValid():return
        e=self.model.rows[index.row()]
        if index.column()==0 or not e.is_dir:
            if self.model.covered(e.path):
                alert(self,'已选择上级目录','如需单独选择，请先在“已选”中取消勾选上级文件夹。');return
            take=e.path not in self.model.picks
            if self.anchor is not None and QApplication.keyboardModifiers() & Qt.ShiftModifier:
                start,end=sorted((self.anchor,index.row()))
                self.model.choose(self.model.rows[start:end+1],take)
            else:
                self.anchor=index.row()
                self.model.choose([e],take)
    def item_open(self,index):
        if index.isValid() and index.column()!=0:
            e=self.model.rows[index.row()]
            if e.is_dir:self.open_folder(e.path)
    def clear_anchor(self):self.anchor=None
    def toggle_rows(self):
        idx=self.table.currentIndex()
        if idx.isValid():self.item_clicked(self.model.index(idx.row(),0))
    def choose_visible(self,checked):self.model.choose(self.model.rows,checked)
    def clear(self):
        self.clear_anchor();self.model.picks.clear();self.model.repaint()
    def inspect_pick(self):
        dlg=QDialog(self);dlg.setWindowTitle('已选项目');dlg.resize(600,380)
        v=layout(dlg,True,(20,20,20,20),12)
        v.addWidget(label('已选项目 · 取消勾选可移除','section'))
        lst=QListWidget()
        for n in sorted(self.model.picks):
            it=QListWidgetItem(n);it.setCheckState(Qt.Checked);it.setToolTip(escape(n));lst.addItem(it)
        v.addWidget(lst)
        h=row(v);h.addStretch()
        b=button('取消');b.clicked.connect(dlg.reject);h.addWidget(b)
        b=button('更新选择','primary');b.clicked.connect(dlg.accept);h.addWidget(b)
        if dlg.exec():
            self.model.picks={lst.item(i).text() for i in range(lst.count()) if lst.item(i).checkState()==Qt.Checked}
            self.model.repaint()
    def use_root(self,path):
        self.root=os.path.normpath(path)
        self.dest.setText(self.root);self.dest.setCursorPosition(len(self.root));self.dest.setToolTip(escape(self.root))
        self.update_pick()
    def change_root(self):
        folder=Path(self.root)
        while not folder.is_dir() and folder!=folder.parent:folder=folder.parent
        new=QFileDialog.getExistingDirectory(self,'选择直接对应资料库的本地目录',str(folder))
        if new:self.use_root(new)
    def selection(self):return sorted(self.model.picks) if self.model.picks else [self.folder]
    def fit_text(self):
        if not self.repo:return
        crumbs=self.repo.name+('  /  '+self.folder.replace('/','  /  ') if self.folder else '')
        self.bread.setToolTip(escape(crumbs));self.bread.setText(self.bread.fontMetrics().elidedText(crumbs,Qt.ElideMiddle,self.bread.width()-3))
        picks=self.model.picks
        if not picks and not self.folder:
            title=f'整库 {amount(self.repo.size)}  ·  自动跳过内容相同的文件' if not self.model.query else '勾选所需项目后，预览本地差异'
        elif len(picks)>1:
            title=f'已选 {len(picks)} 项  ·  保留资料库内的相对路径'
        else:
            path=next(iter(picks)) if picks else self.folder
            title='保存到  '+os.path.normpath(os.path.join(self.root,path))
        if self.hidden_repo():title='请从左侧选择匹配的资料库，或清空搜索条件。'
        self.summary.setToolTip(escape(title))
        self.summary.setText(self.summary.fontMetrics().elidedText(title,Qt.ElideMiddle,self.summary.width()-3))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'bread'):QTimer.singleShot(0,self.fit_text)
    def update_pick(self):
        if not self.repo:return
        m=self.model;self.count.setText(f'{len(m.rows):,} 项')
        n=len(m.picks);self.view_pick.setVisible(bool(n));self.clear_pick.setVisible(bool(n))
        self.view_pick.setText(f'已选 {n:,} 项')
        self.guide.setVisible(not n)
        self.guide.setText('勾选搜索结果后预览' if m.query else '双击进入文件夹，勾选可多选')
        self.allbox.setEnabled(bool(m.rows))
        self.allbox.setChecked(bool(m.rows) and all(e.path in m.picks or m.covered(e.path) for e in m.rows))
        self.primary.setText('预览所选项目' if n else ('请勾选项目' if m.query else '预览当前目录' if self.folder else '预览整库下载'))
        self.controls();self.fit_text();QTimer.singleShot(0,self.fit_text)
    def persist(self):
        try:self.cfg.save();return True
        except Problem as e:alert(self,'保存失败',str(e));return False
    def update_tasks(self):
        n=len(self.cfg.pending)
        self.tasks.setVisible(n>0);self.tasks.setText(f'待继续 ({n})')
    def resume_menu(self):
        menu=QMenu(self)
        for taskid,task in reversed(list(self.cfg.pending.items())):
            title=f"{task['name']}  ·  {task['time']}"
            sub=menu.addMenu(title)
            item=sub.addAction(self.fontMetrics().elidedText(task['root'],Qt.ElideMiddle,380));item.setEnabled(False)
            sub.addAction('重新核对并继续',lambda k=taskid:self.resume(k))
            sub.addAction('移除任务记录',lambda k=taskid:self.forget(k))
        menu.exec(self.tasks.mapToGlobal(self.tasks.rect().bottomLeft()))
    def forget(self,key):
        if alert(self,'移除任务记录','只会移除待继续记录，已下载的本地文件会保留。',True):
            self.cfg.pending.pop(key,None);self.persist();self.update_tasks()
    def resume(self,key):
        if self.busy or self.auto.current:return
        task=self.cfg.pending[key]
        if self.model.picks and not alert(self,'恢复下载','恢复任务将替换当前勾选的项目。是否继续？',True):return
        self.lib_search.clear()
        for i in range(self.libs.count()):
            it=self.libs.item(i);repo=it.data(Qt.UserRole)
            if repo.id!=task['repo']:continue
            self.libs.blockSignals(True);self.libs.setCurrentItem(it);self.libs.blockSignals(False)
            self.repo=repo;self.loaded=False;self.folder='';self.query.clear()
            self.active_id=key;self.model.picks=set(task['paths'])-{''}
            self.once.setChecked(task.get('once',False) or task['root']!=self.cfg.root(repo))
            self.use_root(task['root']);self.model.set_items([])
            self.open_folder('')
            previous=self.done
            def after(items):
                previous(items)
                if self.active_id==key:QTimer.singleShot(0,self.preview)
            self.done=after
            return
        alert(self,'找不到资料库','请确认登录账号和资料库权限后刷新。')
    def preview(self):
        if self.busy or self.auto.current or not self.repo or not self.loaded or self.hidden_repo():return
        if overlaps(self.root, HOME) or contains_program(self.root):
            alert(self,'请选择独立的目录','请选择不包含下载工具、运行库或配置文件的本地文件夹。')
            return
        paths=self.selection()
        if not self.model.picks and self.model.query:return
        task=dict(repo=self.repo.id,name=self.repo.name,paths=paths,root=self.root,once=self.once.isChecked(),time=time.strftime('%m-%d %H:%M'))
        key=hashlib.sha256(json.dumps([task['repo'],paths,os.path.normcase(self.root)]).encode()).hexdigest()[:24]
        self.active_id=key
        def scan():
            snap=self.cloud.snapshot(self.repo,paths,self.stop,self.bridge.progress.emit)
            plan=engine.preview(snap,self.root,self.stop,self.bridge.progress.emit)
            self.cloud.check_account()
            plan.account=self.cloud.account
            return plan
        self.scan_task=(key,task)
        self.async_run('scan',scan,lambda plan:self.review(plan,key,task))
    def review(self,plan,key,task):
        prompt=Review(plan,self)
        answer=prompt.exec();prompt.deleteLater()
        if answer!=QDialog.Accepted:return
        self.cfg.last=self.repo.id
        if not task['once']:self.cfg.roots[self.repo.id]=self.root
        self.cfg.pending[key]=task
        if not self.persist():return
        self.update_tasks()
        self.async_run('download',lambda:engine.execute(plan,self.cloud,self.stop,self.bridge.progress.emit),
                       lambda result:self.complete(plan,key,task,result))
    def complete(self,plan,key,task,result):
        retryable=result.cancelled or result.failed or result.changed
        if not retryable:
            self.cfg.pending.pop(key,None)
        self.persist();self.update_tasks()
        popup=Summary(result,plan,self)
        answer=popup.exec();popup.deleteLater()
        if answer==QDialog.Accepted:
            QTimer.singleShot(0,self.preview)
        else:
            self.active_id=None
            if task['once']:
                self.once.setChecked(False);self.use_root(self.cfg.root(self.repo))
            if not retryable:self.clear()
        self.fit_text()

def setup():
    app=QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName('科大云盘下载工具');app.setOrganizationName('LocalTools')
    app.setStyle('Fusion')
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    font=QFont('Microsoft YaHei UI');font.setPixelSize(13);app.setFont(font)
    app.setWindowIcon(icon('app'));app.setStyleSheet(STYLE)
    return app

def confirm_connection():
    """Ask once before using the local client's session, even on an offline PC."""
    flag=HOME/'connection-consent-v1.txt'
    if flag.is_file():return True
    prompt=QMessageBox()
    prompt.setWindowTitle('首次使用 · 科大云盘下载工具')
    prompt.setTextFormat(Qt.PlainText)
    prompt.setText('是否允许此非官方工具使用本机科大云盘客户端的登录状态？')
    prompt.setInformativeText(
        '允许后，程序会只读访问官方客户端的账号数据库，在内存中使用已有登录凭据，'
        '向 https://pan.ustc.edu.cn/seafile 请求资料库列表与文件。\n\n'
        '工具不另存密码或登录令牌。下载位置、任务记录和同步所需的文件元数据会保存在本机。'
        '默认不开启自动同步或登录时启动。\n\n'
        '若使用共享电脑，请先确认客户端登录的是自己的账号。')
    yes=prompt.addButton('允许并连接',QMessageBox.AcceptRole)
    no=prompt.addButton('退出',QMessageBox.RejectRole)
    prompt.setDefaultButton(no);prompt.setEscapeButton(no)
    prompt.exec()
    if prompt.clickedButton()!=yes:return False
    flag.write_text('consent-v1\n',encoding='ascii')
    return True


def main():
    app=setup()
    HOME.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(HOME/'running.lock'))
    if not lock.tryLock(100):
        if not raise_existing(HOME) and '--tray' not in sys.argv:
            alert(None,'科大云盘下载工具','工具已在运行，请从任务栏或系统托盘打开现有窗口。')
        return 0
    def report(tp,value,trace):
        if not getattr(sys,'frozen',False):sys.__excepthook__(tp,value,trace)
        alert(None,'操作没有完成',protect(value))
    sys.excepthook=report
    if not confirm_connection():return 0
    window=Window();listen(window,HOME)
    if '--tray' not in sys.argv or window.auto.tray is None:window.show()
    return app.exec()

if __name__=='__main__':
    raise SystemExit(main())

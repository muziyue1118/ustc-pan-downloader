"""Schedule one-way downloads. All scheduling and UI activity stays on the Qt thread."""
import hashlib
from html import escape
import json
import os
from pathlib import Path
import sys
from threading import Event, Thread
import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt, QSaveFile, QIODevice, QSettings
from PySide6.QtWidgets import (QApplication, QDialog, QMenu, QSystemTrayIcon, QSizePolicy,
                               QFrame, QHBoxLayout, QMessageBox)
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from cloud import Cloud
from models import Cancelled, Problem, LoginRequired
from sync_core import sync_once
from sync_dialog import SyncDialog
from visual import button, icon, label

INTERVALS = (1, 5, 10, 15, 30, 60)


def norm(path):
    return os.path.normcase(os.path.abspath(path))


def overlaps(a, b):
    a, b = norm(a), norm(b)
    try:
        return os.path.commonpath((a,b)) in (a,b)
    except ValueError:
        return False


def contains_program(root):
    # A program saved in Downloads may safely use a child directory for data.
    # Never allow incoming files to replace the program or its runtime.
    protected = [sys.executable, __file__]
    for filename in protected:
        try:
            if os.path.commonpath((norm(root), norm(filename))) == norm(root):
                return True
        except ValueError:
            continue
    runtime = getattr(sys, '_MEIPASS', None)
    return bool(runtime and overlaps(root, runtime))


def load_record(path):
    if not path.exists():
        return {}
    try:
        result = json.loads(path.read_bytes())
        if isinstance(result, dict):
            return result
    except (OSError, ValueError):
        pass
    raise Problem('无法读取自动同步记录。为保护文件，已暂停该任务。')


def atomic_json(path, obj):
    data = json.dumps(obj, ensure_ascii=False, indent=1).encode('utf-8')
    path.parent.mkdir(exist_ok=True, parents=True)
    file = QSaveFile(str(path))
    if not file.open(QIODevice.WriteOnly) or file.write(data) != len(data) or not file.commit():
        raise Problem('无法保存同步记录，请检查磁盘空间与文件夹权限。')


class Store:
    def __init__(self, home, account):
        self.home = Path(home)
        self.folder = self.home/'auto'/account
        self.path = self.folder/'subscriptions.json'
        self.jobs = load_record(self.path)
        for key, job in self.jobs.items():
            if (not isinstance(job, dict) or type(job.get('enabled')) is not bool
                    or not isinstance(job.get('root'),str) or not os.path.isabs(job['root'])
                    or job.get('minutes') not in INTERVALS or not isinstance(job.get('name'),str)):
                raise Problem('自动同步设置有误，已暂停。请检查配置后重新登录。')

    def location(self, rid, root):
        key = hashlib.sha256((rid+'\n'+norm(root)).encode()).hexdigest()
        return self.folder/key

    def status(self, rid):
        try:
            return load_record(self.location(rid,self.jobs[rid]['root'])/'summary.json')
        except Problem:
            return {}

    def active(self):
        return [rid for rid, opt in self.jobs.items() if opt['enabled']]

    def set(self, repo, values):
        root = os.path.normpath(values['root'])
        if values['enabled']:
            if repo.encrypted:
                raise Problem('加密资料库不能启用自动同步。')
            if (not os.path.isabs(root) or os.path.dirname(root)==root or
                    overlaps(root,self.home) or contains_program(root)):
                raise Problem('请选一个专用于该资料库的本地文件夹，避开磁盘根目录、程序和配置目录。')
            if values['minutes'] not in INTERVALS:
                raise Problem('请选择有效的同步间隔。')
            for rid in self.active():
                if rid!=repo.id and overlaps(root,self.jobs[rid]['root']):
                    raise Problem('保存位置与另一个自动同步任务重叠，请改选独立目录。')
        updated = self.jobs.copy()
        updated[repo.id] = dict(root=root, name=repo.name, minutes=int(values['minutes']),
                                enabled=bool(values['enabled']))
        atomic_json(self.path, updated)
        self.jobs = updated


def ipc_name(home):
    return 'USTCDownloader-'+hashlib.sha256(norm(home).encode()).hexdigest()[:24]


def raise_existing(home):
    sock = QLocalSocket()
    for _ in range(6):
        sock.connectToServer(ipc_name(home))
        if sock.waitForConnected(240):
            sock.disconnectFromServer()
            return True
        sock.abort()
        time.sleep(.15)
    return False


def listen(window, home):
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.UserAccessOption)
    def activate():
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            sock.disconnectFromServer()
            sock.deleteLater()
        window.auto.show_main()
    server.newConnection.connect(activate)
    server.listen(ipc_name(home))


def startup_settings():
    return QSettings(r'HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run',
                     QSettings.NativeFormat)


def startup_command():
    return '"'+os.path.normpath(sys.executable)+'" --tray'


class Manager(QObject):
    finished=Signal(object,object)
    pulse=Signal(str)
    def __init__(self,window,home,top,content,*,tray=True):
        super().__init__(window)
        self.w=window
        self.home=Path(home)
        self.store=None
        self.current=None
        self.due={}
        self.status={}
        self.running_text=''
        self.reconnect=0
        self.shutting=False
        self.tray=None
        self.warned_hide=False
        self.launch=button('自动同步','link','refresh','设置当前资料库的自动同步')
        self.launch.clicked.connect(self.configure)
        top.insertWidget(3,self.launch)
        self.band=QFrame()
        self.band.setObjectName('notice')
        line=QHBoxLayout(self.band);line.setContentsMargins(12,4,8,4);line.setSpacing(8)
        self.tag=label('','blue')
        self.detail=label('','sub')
        self.detail.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        line.addWidget(self.tag);line.addWidget(self.detail,1)
        self.now=button('立即检查','link')
        self.now.clicked.connect(self.check_clicked)
        self.gear=button('设置','link')
        self.gear.clicked.connect(self.configure)
        line.addWidget(self.now);line.addWidget(self.gear)
        content.insertWidget(1,self.band)
        self.band.hide();self.launch.setEnabled(False)
        self.finished.connect(self.finish,Qt.QueuedConnection)
        self.pulse.connect(self.progress,Qt.QueuedConnection)
        if tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray=QSystemTrayIcon(icon('app'),self)
            self.menu=QMenu(window)
            self.menu.aboutToShow.connect(self.fill_menu)
            self.tray.setContextMenu(self.menu)
            self.tray.activated.connect(self.activated)
            self.tray.messageClicked.connect(self.show_main)
            self.tray.setToolTip('科大云盘下载工具')
            self.tray.show()
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(2500)
        QApplication.instance().aboutToQuit.connect(self.end)

    def fill_menu(self):
        self.menu.clear()
        self.menu.addAction('打开科大云盘下载工具',self.show_main)
        if self.store:
            active=self.store.active()
            if active:
                self.menu.addSeparator()
                for rid in active:
                    job=self.store.jobs[rid]
                    title=job['name'].replace('&','&&')
                    a=self.menu.addAction(title+'  ·  '+str(job['minutes'])+' 分钟')
                    a.triggered.connect(lambda checked=False,r=rid:self.manage(r))
                a=self.menu.addAction('立即检查所有同步任务',self.check_all)
                a.setEnabled(not self.current)
        self.menu.addSeparator()
        if os.name=='nt' and getattr(sys,'frozen',False):
            a=self.menu.addAction('登录 Windows 时自动运行')
            a.setCheckable(True)
            a.setChecked(startup_settings().value('USTCDownloader')==startup_command())
            a.triggered.connect(self.set_startup)
        self.menu.addAction('退出并停止同步',self.exit_app)

    def set_startup(self,enabled):
        st=startup_settings()
        if enabled:st.setValue('USTCDownloader',startup_command())
        elif st.value('USTCDownloader')==startup_command():st.remove('USTCDownloader')
        st.sync()
        if st.status()!=QSettings.NoError:
            self.show_main()
            QMessageBox.warning(self.w,'登录时启动','Windows 未能保存这个选项，请检查系统权限。')

    def activated(self,reason):
        if reason in (QSystemTrayIcon.Trigger,QSystemTrayIcon.DoubleClick):
            self.show_main()

    def show_main(self):
        self.w.showNormal() if self.w.isMinimized() else self.w.show()
        self.w.raise_();self.w.activateWindow()
        modal=QApplication.activeModalWidget()
        if modal:modal.raise_();modal.activateWindow()

    def notify(self,text,warning=False):
        if self.tray:
            self.tray.showMessage('科大云盘下载工具',text,
                QSystemTrayIcon.Warning if warning else QSystemTrayIcon.Information,4500)

    def manage(self,rid):
        self.show_main()
        if self.w.busy or QApplication.activeModalWidget():return
        repo=next((r for r in self.w.repos if r.id==rid),None)
        if repo is None and self.store and rid in self.store.jobs:
            from models import Repo
            repo=Repo(rid,self.store.jobs[rid]['name'])
        if repo is not None:self.configure(repo=repo)

    def attach(self):
        self.store=None;self.status={};self.due={};self.reconnect=0
        try:self.store=Store(self.home,self.w.cfg.file.stem)
        except Problem as e:
            self.notify(str(e),True);self.render();return
        for rid in self.store.active():
            self.status[rid]=self.store.status(rid)
            self.due[rid]=time.time()+1
        self.render()

    def detach(self):
        if self.current:
            self.stop.set()
        self.render()

    def configure(self,checked=False,repo=None):
        w=self.w;repo=repo or w.repo
        if not self.store or not repo or w.busy or self.shutting or not w.cloud:return
        cfg=self.store.jobs.get(repo.id)
        root=w.cfg.root(repo)
        if w.repo==repo and not w.once.isChecked():root=w.root
        before=self.status.get(repo.id,{})
        dlg=SyncDialog(repo.name,root,cfg,before,self.current==repo.id,w)
        if not dlg.exec():
            dlg.deleteLater();return
        values=dlg.values;check=dlg.check_now
        dlg.deleteLater()
        try:
            self.store.set(repo,values)
        except (Problem,OSError) as exc:
            QMessageBox.warning(w,'无法保存',str(exc) if isinstance(exc,Problem) else '本机无法写入同步配置。')
            return
        rid=repo.id
        if not values['enabled']:
            self.due.pop(rid,None)
            if self.current==rid:self.stop.set()
        else:
            if not cfg or cfg['root']!=values['root']:
                self.status[rid]=self.store.status(rid)
            self.due[rid]=0 if check or not cfg or not cfg['enabled'] or cfg['root']!=values['root'] else time.time()+values['minutes']*60
        self.render()
        QTimer.singleShot(20,self.tick)

    def check_all(self):
        if self.store:
            for rid in self.store.active():self.due[rid]=0
            self.tick()

    def check_clicked(self):
        if self.w.repo and self.enabled(self.w.repo.id):
            rid=self.w.repo.id
            self.due[rid]=0
            self.tick()

    def enabled(self,rid):
        return self.store and self.store.jobs.get(rid,{}).get('enabled',False)

    def render(self):
        w=self.w
        rid=w.repo.id if w.repo else ''
        show=bool(rid and self.enabled(rid) and w.cloud)
        can=bool(self.store and w.repo and not w.busy and not self.shutting and not w.hidden_repo())
        self.launch.setEnabled(can)
        self.launch.setText('自动同步')
        self.band.setVisible(show or bool(self.current and w.cloud))
        self.now.setVisible(show and not self.current)
        self.gear.setVisible(show)
        self.gear.setEnabled(can);self.now.setEnabled(can)
        if self.current:
            item=self.store.jobs[self.current]
            self.tag.setText('同步中' if self.enabled(self.current) else '正在停止')
            name=item['name']+'  ·  ' if rid!=self.current else ''
            info=name+self.running_text
            self.detail.setText(info)
            self.detail.setToolTip(escape(info))
            self.detail.setStyleSheet('')
        elif show:
            opt=self.store.jobs[rid]
            self.tag.setText('自动同步  ·  每 '+str(opt['minutes'])+' 分钟')
            st=self.status.get(rid,{})
            msg=st.get('message') or '等待首次检查'
            if st.get('last'):msg=st['last'][-8:]+'  '+msg
            if norm(w.root)!=norm(opt['root']):msg='同步至 '+opt['root']+'  ·  '+msg
            self.detail.setText(msg);self.detail.setToolTip(escape(msg+'\n'+opt['root']))
            self.detail.setStyleSheet('color:#ad590f' if st.get('errors') or st.get('conflicts') else '')
        if self.tray:
            summary='科大云盘下载工具'
            if self.current:summary+=' · '+self.running_text
            elif not w.cloud:summary+=' · 等待连接'
            elif self.store:summary+=' · '+str(len(self.store.active()))+' 个自动同步任务'
            self.tray.setToolTip(summary[:110])
        if self.current:
            w.primary.setEnabled(False);w.tasks.setEnabled(False);w.connect_btn.setEnabled(False)

    @Slot(str)
    def progress(self,text):
        if self.current:
            self.running_text=text;self.render()

    def tick(self):
        w=self.w
        if self.shutting or self.current or w.busy or w.closing or QApplication.activeModalWidget() or QApplication.activePopupWidget():
            return
        clock=time.time()
        if not w.cloud:
            if self.reconnect and clock>=self.reconnect:
                self.reconnect=clock+90
                w.login()
            return
        if not self.store:return
        candidates=sorted((deadline,rid) for rid,deadline in self.due.items()
                          if self.enabled(rid) and deadline<=clock)
        if not candidates:return
        deadline,rid=candidates[0]
        opt=self.store.jobs[rid]
        repo=next((r for r in w.repos if r.id==rid),None)
        self.current=rid
        self.running_text='检查云端版本…'
        self.stop=stop=Event()
        self.due.pop(rid,None)
        self.render()
        cloud=w.cloud
        state=self.store.location(rid,opt['root'])
        # When the user requests a check, revisit lingering conflicts even if HEAD is unchanged.
        force=bool(deadline==0 and self.status.get(rid,{}).get('conflicts'))
        def update(phase,count,total,nvol,vol,received):
            detail=f'{count:,} / {total:,}' if total else (f'{count:,}' if count else '')
            self.pulse.emit(phase+('  '+detail if detail else '…'))
        def work():
            value=err=None
            try:
                if repo is None:raise Problem('当前账号无法访问这个资料库，请刷新账号。')
                try:cloud.check_account()
                except LoginRequired:
                    fresh=Cloud()
                    if fresh.account!=cloud.account:
                        raise LoginRequired('账号已切换，请刷新账号。')
                    active=fresh
                else:active=cloud
                value=sync_once(active,repo,opt['root'],state,stop,update,force=force)
            except Exception as exc:
                err=exc
            try:self.finished.emit(value,err)
            except RuntimeError:pass  # The user has ended the Windows session.
        Thread(target=work,daemon=True).start()

    @Slot(object,object)
    def finish(self,result,error):
        rid=self.current
        if rid is None:return
        self.current=None
        opt=self.store.jobs[rid]
        old=self.status.get(rid,{})
        conflicted=old.get('conflicts',{})
        failed=old.get('errors',{})
        aborted=isinstance(error,Cancelled) or bool(result and result.cancelled)
        if error is not None:
            message=str(error) if isinstance(error,Problem) else '暂时无法同步，请检查网络或磁盘。'
            failed={'自动同步':message}
        elif result and not aborted:
            conflicted=result.conflicts
            failed=result.errors
            if failed or conflicted:
                message=f'已更新 {result.written:,} 个 · {len(conflicted):,} 个冲突 · {len(failed):,} 项失败'
            elif result.changed:message='云端又有更新，稍后再检查'
            elif result.written:message=f'已更新并校验 {result.written:,} 个文件'
            else:message='云端无新变化' if result.unchanged else f'已核对 {result.total:,} 个文件'
        if self.enabled(rid):
            delay=10 if result and result.changed and not failed else opt['minutes']*60
            self.due[rid]=time.time()+delay
            if not aborted:
                summary=dict(message=message,last=time.strftime('%Y-%m-%d %H:%M:%S'),
                             conflicts=conflicted,errors=failed,
                             written=result.written if result else 0,
                             total=result.total if result else old.get('total',0))
                if result and result.written:
                    summary['last_download']=summary['last']
                elif 'last_download' in old:summary['last_download']=old['last_download']
                self.status[rid]=summary
                try:atomic_json(self.store.location(rid,opt['root'])/'summary.json',summary)
                except (Problem,OSError):summary['message']+=' · 无法保存状态'
                if (failed or conflicted) and (failed!=old.get('errors',{}) or conflicted!=old.get('conflicts',{})):
                    self.notify(opt['name']+'：'+message,True)
                elif result and result.written:
                    self.notify(opt['name']+'：'+message)
                if not error and result and not result.unchanged and self.w.repo and self.w.repo.id==rid and not self.w.busy and not self.w.model.picks and not self.w.model.query and self.w.isVisible() and not QApplication.activeModalWidget():
                    self.w.refresh_dir()
        self.w.controls()
        if self.shutting:
            QApplication.quit()
            return
        QTimer.singleShot(100,self.tick)

    def allow_tray(self):
        return bool(self.tray and self.store and (self.store.active() or self.current))

    def hide(self):
        self.w.hide()
        if not self.warned_hide:
            self.warned_hide=True
            self.notify('已在后台继续同步。双击桌面快捷方式重新打开，右键托盘图标可退出。')

    def end(self):
        self.timer.stop()
        if self.current:self.stop.set()
        if self.tray:self.tray.hide()

    def exit_app(self):
        if QApplication.activeModalWidget() or self.w.busy in ('scan','download'):
            self.show_main()
            self.notify('请先关闭对话框或暂停手动下载，然后再退出。')
            return
        self.shutting=True
        self.timer.stop()
        if self.current:
            self.stop.set()
            self.running_text='正在安全退出…'
            self.render()
        else:QApplication.quit()

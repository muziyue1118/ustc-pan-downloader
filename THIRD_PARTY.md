# 第三方组件与许可证

本项目自己的代码按 [MIT 许可证](LICENSE) 发布。Windows 便携包包含以下第三方组件，各组件保留上游版权声明和许可条款。解压后可在 `licenses/versions.txt` 查看具体版本，在 `licenses/` 查看随包附带的许可原文和声明。

## Qt 和 Qt for Python

图形界面使用 Qt 6.12.1、[PySide6 Essentials 6.12.1](https://pypi.org/project/PySide6-Essentials/6.12.1/) 和 [Shiboken6 6.12.1](https://pypi.org/project/shiboken6/6.12.1/)。上述开源库由 The Qt Company Ltd. 和各自的贡献者拥有版权。本应用按 GNU LGPL 第 3 版使用这些库，未修改上游库源码。随包附带的 [LGPL 第 3 版](licenses/LGPL-3.0-only.txt) 与 [GPL 第 3 版](licenses/GPL-3.0-only.txt) 来自 [Qt 6.12.1 许可证目录](https://github.com/qt/qtbase/tree/v6.12.1/LICENSES)。

| 组件 | 对应版本完整源码 | 官方发布目录 |
| --- | --- | --- |
| Qt 6.12.1 | [qt-everywhere-src-6.12.1.zip](https://download.qt.io/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.zip) | [Qt 6.12.1 源码与校验信息](https://download.qt.io/official_releases/qt/6.12/6.12.1/single/) |
| PySide6、Shiboken6 6.12.1 | [pyside-setup-everywhere-src-6.12.1.zip](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.zip) | [Qt for Python 6.12.1 源码与校验信息](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) |

如果上游迁移下载地址，可在 [Qt 官方归档](https://download.qt.io/archive/) 按上表文件名查找，或从 [Qt 源码仓库](https://code.qt.io/cgit/qt/qt5.git/) 和 [Qt for Python 源码仓库](https://code.qt.io/cgit/pyside/pyside-setup.git/) 取得 `v6.12.1` 标签及相应子模块。Qt 内部第三方代码的归属和许可可查阅 [Qt 第三方声明](https://doc.qt.io/qt-6/licenses-used-in-qt.html) 和 [Qt for Python 第三方声明](https://doc.qt.io/qtforpython-6/licenses.html)。

### 替换动态库

便携包把 Qt 动态库、Python 扩展与插件放在 `_internal/` 下。使用者可以修改这些库，也可以为调试库的修改而进行逆向工程。更换前请从系统托盘退出程序并备份便携包，把自行编译且接口兼容的 Windows x64 库和插件放回相应位置。涉及 Python 层修改时，可使用本项目源码和替换后的依赖重新构建。

## 运行环境与网络依赖

| 组件 | 许可与来源 |
| --- | --- |
| CPython 3.13 | [Python 许可证及第三方声明](https://docs.python.org/3.13/license.html)。便携包内为 `licenses/CPython.txt`。在 [Python 源码下载目录](https://www.python.org/ftp/python/) 按版本号查找对应的 Python 源码压缩包。 |
| SQLite | [SQLite 公有领域声明](https://www.sqlite.org/copyright.html) 和 [历史版本源码](https://www.sqlite.org/chronology.html)。 |
| OpenSSL 3 | [Apache 2.0 许可证](https://openssl-library.org/source/license/) 和 [OpenSSL 发布版本](https://github.com/openssl/openssl/releases)。 |
| [Requests](https://pypi.org/project/requests/) | Apache 2.0，随包附带 LICENSE 和 NOTICE。 |
| [urllib3](https://pypi.org/project/urllib3/) 和 [charset-normalizer](https://pypi.org/project/charset-normalizer/) | MIT。 |
| [idna](https://pypi.org/project/idna/) | BSD 3-Clause。 |
| [certifi](https://pypi.org/project/certifi/) | 随附的 CA 证书集合采用 [Mozilla Public License 2.0](https://www.mozilla.org/MPL/2.0/)。 |

获取上述 Python 软件包的精确版本源码时，打开 `licenses/versions.txt` 中对应的 PyPI 版本链接，进入 **Download files**，选择 **Source Distribution**。

## 打包工具

Windows 版由 PyInstaller 6.22.3 打包。启动程序的许可包含发行例外，详见随包附带的 `licenses/pyinstaller/COPYING.txt` 和 [PyInstaller 许可说明](https://pyinstaller.org/en/stable/license.html)。对应源码可从 [PyInstaller 6.22.3 发布页](https://pypi.org/project/pyinstaller/6.22.3/) 获取。

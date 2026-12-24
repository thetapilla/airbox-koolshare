<div align="center">

<img src="plugin/res/icon-airbox.png" width="96" alt="Airbox 图标">

# Airbox

Koolshare 软件中心基于 sing-box 内核的代理插件<br>
一份配置决定分流，直连流量留在内核

[![最新版本](https://img.shields.io/github/v/release/thetapilla/airbox-koolshare?label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC)](https://github.com/thetapilla/airbox-koolshare/releases/latest)
[![Plugin checks](https://github.com/thetapilla/airbox-koolshare/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/thetapilla/airbox-koolshare/actions/workflows/test.yml)

**[下载安装包](https://github.com/thetapilla/airbox-koolshare/releases/latest)** · [使用指南](docs/USER-GUIDE.md) · [更新记录](CHANGELOG.md)

</div>

## 功能

- **配置写什么就是什么**：接管哪些流量、哪些走代理，都写在 sing-box 配置里，插件没有另外的分流设置。
- **直连流量留在内核**：不走代理的连接由路由器内核直接转发，不经过核心。接管流量的防火墙规则由 sing-box 自己安装和撤掉。
- **出问题先恢复网络**：核心异常退出时马上撤掉规则，网络回到固件默认，再自动重试；一直起不来就停手，不影响上网。
- **自动补回规则**：固件重建防火墙、清掉策略路由，或者别的插件误删规则以后，插件让核心重新装上。
- **多份配置**：上传、改名、切换，或者直接在页面里编辑。切换和保存之前先让核心检查，有错就指出在哪一行；新配置启动不了时自动换回原来的。
- **单独更新核心**：核心由本项目用官方源码编译并签名，分 lite 和 full 两个版本、四个更新通道。GitHub 下载失败时自动改用镜像。

## 快速开始

1. 按[下表](#选择安装包)选择安装包，从 [Releases](https://github.com/thetapilla/airbox-koolshare/releases/latest) 下载。上传前不要改文件名。
2. 在软件中心的「离线安装」页面上传安装包。
3. 打开 Airbox 页面，点「上传配置」选一份 sing-box 配置；还没有配置的话，点「从示例新建」，改成自己的代理服务器和规则。
4. 打开右上角的开关。

配置里必须写对的几处，见[写配置](docs/USER-GUIDE.md#写配置)。

> [!NOTE]
> 固件需要 Koolshare 软件中心。安装时会核对内核功能、命令和空间，缺少哪一项就写明并停止，不改动任何东西。空间要求见[使用指南](docs/USER-GUIDE.md#安装升级和卸载)。

## 选择安装包

按机型选择；拿不准就用通用包，它包含两种架构，安装时按内核自动选择。

| 安装包后缀 | 适用机型 | 核心架构 |
| --- | --- | --- |
| `_hnd` | 下面没有列出的机型，例如 RT-AX58U、RT-AX86U Pro、RT-BE86U | ARM32 |
| `_hnd64` | 上面这些机型里 Linux 内核是 64 位的，例如 RT-AX86U Pro | ARM64 |
| `_mtk` | 天选游戏路由 `TX-AX6000`<br>TUF GAMING 小旋风 Pro `TUF-AX4200Q`<br>`RT-AX57_Go`<br>ROG 魔盒 `GS7`<br>ROG 魔盒 Air `GS7_Air`<br>ROG 魔盒 X `GS-BE7200X`<br>灵耀魔方 Pro WiFi7 BE9400 `ZenWiFi_BT8P` | ARM64 |
| `_ipq32` | 灵耀魔方 WiFi7 BE3600 `ZenWiFi_BD4` | ARM32 |
| `_qca` | `RT-AX89X` | ARM32 |
| `_universal` | 以上全部机型 | ARM32 + ARM64 |

机型名称后面的编号是固件中的型号标识。内核是 64 位时建议用 `_hnd64` 或通用包：32 位核心用不上 CPU 的 AES 指令。内核是 32 位的路由器装 `_hnd64` 时，安装器在改动任何东西之前停止。

TUF GAMING 小旋风 Pro WiFi7（TUF-BE6500）的内核缺少核心需要的功能，不能使用。

> [!IMPORTANT]
> 真机只在 RT-AX86U Pro 和 RT-BE86U 上测试过。其他机型用固件里的组件和模拟环境测试，详见[测试指南](docs/TESTING.md)。

## 文档

| 文档 | 内容 | 读者 |
| --- | --- | --- |
| [使用指南](docs/USER-GUIDE.md) | 安装、写配置、自动恢复、更换核心、常见问题 | 用户 |
| [更新记录](CHANGELOG.md) | 各版本的改动和升级说明 | 用户 |
| [架构与接口约定](CONTRACT.md) | 目录、运行状态、页面接口、核心索引 | 开发者 |
| [构建与发布](docs/BUILD.md) | 编译核心、打包、签名和发布 | 维护者 |
| [测试指南](docs/TESTING.md) | 自动化检查、真实固件和设备验证 | 维护者 |

## 来源与许可

Airbox 由 [ThetaPilla](https://github.com/thetapilla) 编写和维护，使用 [GPL-3.0](LICENSE) 许可。

核心是 [sing-box](https://github.com/SagerNet/sing-box)，用官方源码编译，源码没有改动，同样遵循 GPL-3.0，详见 [NOTICE](NOTICE)。本项目不是 sing-box 官方项目，与其没有关联。

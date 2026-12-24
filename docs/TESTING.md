# 测试指南

本文说明怎样验证插件，以及各项测试覆盖什么。构建见[构建与发布](BUILD.md)，日常排障见[使用指南](USER-GUIDE.md#常见问题)。

## 自动化检查

在仓库根目录执行。

| 命令 | 验证范围 | 先要有 |
| --- | --- | --- |
| `python3 tools/run_tests.py` | 测试工具、打包、核心的编译配方、发布和镜像、文档 | |
| `python3 tools/test_busybox.py` | 路由器脚本：配置文件、网络现场、启停和恢复、核心更新、页面接口、安装和卸载 | |
| `node tests/ui/test_ui.mjs` | 页面，在真实的 Chrome 里，后台是假路由器 | |
| `python3 tools/smoke_core.py` | 四个真实核心：版本、编译标签、示例配置、full 多出来的协议 | 四个核心 |
| `python3 tools/smoke_net.py` | 真实核心、真实流量的网络实验 | 64 位 lite 核心 |
| `python3 tools/smoke_install.py` | 六个真实安装包：安装、使用、升级、卸载 | 安装包 |
| `python3 tools/smoke_httpdb.py` | 在真实固件的程序上安装和使用，见[真实固件](#真实固件) | 安装包、固件 |

`run_tests.py` 和 `test_busybox.py` 用同一个运行器：每个测试一个进程，默认用满所有 CPU，先跑上次最慢的。可以列出要跑的模块、类或方法，`-j N` 指定进程数，`--shard K/N` 只跑其中一片，`-q` 只显示失败的。

### 路由器脚本

测试在容器里用 BusyBox 1.25.1 运行脚本，编译选项照固件设置：shell 算术是 32 位，没有 `command` 内置命令，也没有 `od`、`stat`、`timeout`、`setsid`、`mkfifo`、`mktemp`、`sha256sum`。固件命令由有状态的替身代替，替身会记录每次调用，也模拟固件的脾气，例如 iptables 1.4.15 不认 `-w`、防火墙正忙时以 4 退出、列设置时有项被删就会漏掉一个。

核心启动次数有测试把关：读状态和每分钟检查都是 0 次，切换是检查 1 次加运行 1 次，开机只运行 1 次。

安装器的每一步都逐个弄失败过，每次都要退回安装前的样子。

### 网络实验

`smoke_net.py` 用网络命名空间搭出局域网、访客网、路由器和外网，路由器上是固件同版本的 BusyBox 和 iptables。每个场景一个容器，同时跑：

| 场景 | 验证什么 |
| --- | --- |
| `example` | 名单内走代理，其余直连且不经过核心，访客网和路由器自身不受影响；设备从别的代理带来的假地址不会认错 |
| `udp`、`dpi` | 一条直连 UDP 流只问核心一次，端口转发正常；核心启动之前就有的流继续通；后者模拟 AiProtection 改写连接标记，长连接也不断 |
| `marks` | AiProtection 的流编号用到 Tailscale 的标记位以后，走代理的 UDP 仍然每个包都有回应；Tailscale 先启动、后启动、防火墙重建以后都一样，核心启动之前就有的流也一样 |
| `ipv6` | tun 有 IPv6 地址时，名单内的 IPv6 网站走代理（TCP 和 UDP），直连的留在内核，拒绝的连不上，从外面连进来的连接照常有回应，设备向路由器的 IPv6 地址查的域名由核心回答，从一个端口连着问也一样；6000 个包的长连接不断，包括连到路由器自己的 |
| `ipv6_dpi`、`ipv6_idle` | 同上，AiProtection 的引擎在运行。前者给路由器自己的连接逐包计数，后者不数，每次改写整个标记 |
| `ipv6_off` | 固件的 IPv6 关着、tun 却写了 IPv6 地址时，插件写明原因，不启动核心，也不留下任何改动；只写 IPv4 地址的配置照常工作。固件只是在重启网络时，IPv6 恢复以后核心自己启动起来 |
| `router`、`router_dpi`、`router_idle` | 接管路由器自己和访客网络，IPv4 和 IPv6：路由器自己的长连接、成批发出的 UDP 按规则走，通过 `loopback_address` 连得回自己；设备的连接、从设备和外网连到路由器的连接不受影响。后两个有引擎在运行，同上 |
| `leaving` | 离开路由器的包不带核心的标记，核心启动和停止的当口也一样，核心崩溃时直连的包也一样；tun 没有 IPv6 地址时核心自己发出的 IPv6 包也一样；固件重建规则以后，每分钟检查补回 |
| `qos` | 标记写成 `0x3000`、`0x4000`、`0x5000` 时，固件的传统 QoS 的五个级别都正常，上传整形认得出级别；用示例的标记会冲突 |
| `forward` | 核心主动发给设备的包能通过固件的防火墙：走代理的 UDP 收得到别的地址发来的回应，`loopback_address` 能连回设备自己；固件禁止的设备仍然连不上；防火墙重建以后一样 |
| `route` | 只用 auto_route、`stack` 写 `system` 时，IPv4 和 IPv6 都通；防火墙重建以后恢复放行，核心不重新加载 |
| `crash`、`hang` | 核心崩溃或不响应以后，直连先恢复，代理随后恢复 |
| `rebuild`、`rule_flush` | 固件重建防火墙、清掉策略路由以后补回规则，规则只有一份 |
| `trespass` | 别的插件按文字删掉核心的一批规则以后（fancyss 停用时就这样做），每分钟检查让规则全部回来，核心不再空转 |
| `stop`、`giveup` | 停止或停手以后，规则、路由、网卡和内核参数与启动前逐项相同 |
| `slow`、`quiet` | 规则集要等 22 秒才下载完时，启动和重新加载都等到完成，同一个核心只收到一次信号；规则集马上就能下载完时，重新加载也只收到一次。后者的日志级别不显示启动信息。一直等不到的，核心被结束 |

### 持续集成

[Plugin checks](../.github/workflows/test.yml) 在每次推送和拉取请求时运行除真实固件和 `smoke_core.py` 以外的全部检查；四个核心的冒烟测试在 [Core release](../.github/workflows/core-release.yml) 编译新核心时运行。路由器脚本的测试分三片，按 [tests/durations.json](../tests/durations.json) 里记下的耗时分配。耗时变化大时，用最近一次运行刷新它：

```sh
python3 tools/update_test_durations.py <RUN_ID>
```

## 真实固件

`smoke_httpdb.py` 在网络实验的路由器上运行从固件里提取的用户态：BusyBox、curl、openssl、dbus 数据库、软件中心和它的网页服务 httpdb 都是固件自己的。固件文件不能放进仓库，用 `--firmware-root` 指定提取好的根目录：

```sh
python3 tools/smoke_httpdb.py --firmware-root .../RT-AX86U_PRO/rootfs --firmware-root .../RT-BE86U/rootfs
python3 tools/smoke_httpdb.py --firmware-root .../RT-AX86U_PRO/rootfs --page --shots shots
```

- 第一条通过软件中心安装安装包，把页面的每个动作走一遍，触发 WAN 和防火墙事件，运行中升级，再由软件中心卸载，最后核对文件、设置、定时任务和网络都与安装前一致。
- `--page` 用 Chrome 打开固件自己的网页框架里的插件页，上传配置、启动、编辑、保存，检查四种皮肤，并保存截图。

路由器上的软件中心会在线更新，比固件自带的新。要用现在这一版来测，先复制一份固件根目录，把路由器 `/koolshare` 里软件中心自己的文件放进副本的 `rom/etc/koolshare`：`bin/sc-endpoint`、`bin/sc-platform`、`bin/httpdb`、`bin/kscore.sh`、`bin/ks-*.sh`、`scripts/base.sh`、`scripts/ks_*.sh`、`webs/Module_Soft*.asp`、`res/softcenter*`、`res/soft-v19`、`res/layer`、`.soft_ver` 和 `.valid`。路由器的 `bin` 里指向 `/rom/etc/koolshare` 的链接不要放进去。

固件的 32 位程序由 QEMU 运行，它不能把防火墙和路由的调用交给内核，所以 iptables 和 ip 用本机编译的同类程序代替；nvram 用文件代替。

## 设备验证

发布前在真机上确认：

1. 用软件中心安装，添加配置，打开开关。名单内外的网站、UDP 应用、端口转发和访客网络都正常。
2. 结束核心进程，直连不断，几秒后代理恢复。
3. 在固件页面改一项防火墙设置让它重建规则，代理随后恢复。
4. 把核心从 lite 换成 full，再换回来。
5. 重启路由器，核心自动启动。
6. 关掉开关并卸载，网络正常，`/koolshare` 里没有留下文件。

### 已做过的验证

2026 年 12 月在 RT-AX86U Pro（64 位 4.19 内核，开着 AiProtection）上，用正式安装包和一块单独的网卡做过：安装、启动、名单内外的 TCP 和 UDP、启动前就有的 UDP 流、崩溃恢复、替换不响应的核心、补回规则、运行中升级、分别从 GitHub 和镜像更换核心、停止和卸载，还有插件文件残缺时的卸载。卸载后防火墙规则、路由、内核参数和文件都与安装前一致。这次没有经过软件中心安装，没有接管真实局域网，也没有重启路由器。

| 操作 | 耗时 |
| --- | --- |
| 打开开关到运行 | 5.2 秒 |
| 核心崩溃后撤净规则、恢复代理 | 0.3 秒、11 秒 |
| 规则丢失后补回 | 6 秒 |
| 停止 | 1 秒 |
| 页面读一次状态 | 0.07 秒 |
| 每分钟检查一次 | 0.2 秒 |

同月在 RT-BE86U（4.19 内核，开着 AiProtection 和 HW AQM，固件的 IPv6 关着）上，用同一套组件和一块单独的网卡做过：

- 流量：名单内外的 TCP 和 UDP、连到路由器自己的长连接、`loopback_address`。直连和走代理的上传都进 AQM 管的那个硬件队列。
- 恢复：核心崩溃、规则丢失。临时给测试网卡打开 IPv6，IPv6 的长连接和 DNS 也正常。
- 管理：经过软件中心安装、运行中升级、lite 和 full 互换、更换到一半被中断、卸载。卸载后的文件、设置和网络都与安装前一致。

没有接管真实局域网，也没有重启路由器。

不方便动用真实局域网时，可以把 `AIRBOX_ROOT`、`AIRBOX_RUN`、`AIRBOX_WEB` 和 `AIRBOX_PATH` 指向临时目录，配置里的 `include_interface` 写一块单独的网卡，这样只有那块网卡上的流量会被接管。

## 没有覆盖的范围

- 除 RT-AX86U Pro 和 RT-BE86U 以外的真机，以及 4.1 内核。
- 在真机上接管真实局域网：长时间负载、硬件加速。
- 在真机上接管路由器自己的流量，以及和固件的传统 QoS 一起用。
- OpenVPN、OpenConnect、IKEv2 和 SSTP 的实际连接。

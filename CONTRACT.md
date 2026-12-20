# 架构与接口约定

本文写给维护后台、页面和构建工具的开发者。用户操作见[使用指南](docs/USER-GUIDE.md)，编译和发布见[构建与发布](docs/BUILD.md)。

| 信息 | 以哪里为准 |
| --- | --- |
| 插件版本 | [VERSION](VERSION) |
| 预装核心 | [tools/bundled_core.json](tools/bundled_core.json) |
| 核心的编译标签和大小上限 | [tools/core_recipe.json](tools/core_recipe.json) |

## 组件

| 组件 | 职责 |
| --- | --- |
| `airbox_lib.sh` | 路径、锁、日志、JSON 和状态 |
| `airbox_store.sh` | 配置文件 |
| `airbox_net.sh` | 核心以外的网络现场：iptables 包装、内核参数、规则的清理和核对 |
| `airbox_core.sh` | 检查、启停、恢复、切换 |
| `airbox_update.sh` | 核心索引、下载、替换 |
| `airbox_service` | 固件事件、每分钟任务、守护脚本和命令行的入口 |
| `airbox_api` | 页面的入口 |

脚本只用固件自带的命令，以 BusyBox 1.25.1 的 ash 和 awk 为准。shell 算术是 32 位；`od`、`stat`、`timeout`、`setsid`、`mkfifo`、`mktemp`、`sha256sum` 在部分机型上没有，都不使用。防火墙规则和策略路由由核心自己安装和撤掉，插件只负责在核心没能撤掉时清理。

## 目录

测试可以用 `AIRBOX_ROOT`、`AIRBOX_RUN`、`AIRBOX_WEB`、`AIRBOX_PROC` 和 `AIRBOX_PATH` 指向隔离的目录和命令。

| 名称 | 默认路径 | 内容 |
| --- | --- | --- |
| `DATA` | `/koolshare/airbox` | `core/sing-box`、`core/info`、`release.pem` 和核心的工作目录 `work` |
| `CONF` | `/koolshare/configs/airbox` | 每份配置一个文件，文件名就是页面上的名字；`.active` 记录选用的是哪一份 |
| `RUN` | `/var/run/airbox` | 运行状态，权限 0700，重启路由器后清空。已经存在但不属于 root、或者是符号链接时不使用 |
| `WEB` | `/tmp/upload` | 软件中心的上传目录，浏览器经 `/_temp/` 读取 |

`core/info` 是一行 `core <编号> <版本> <架构> <大小> <SHA-256>`，格式和核心索引里的一样。核心的编号是 `<sing-box 版本>-r<构建号>`。

dbus 里只有两项设置：`airbox_enable`（`1` 为启用）和 `airbox_channel`（`release`、`rc`、`beta` 或 `alpha`，没选过时按已装核心的版本判断）。软件中心的登记键是 `softcenter_module_airbox_<字段>`。配置内容不进 dbus 和日志。

`RUN` 里的文件：

| 文件 | 内容 |
| --- | --- |
| `lock` | 操作锁，用 `flock` 锁描述符 9。会比操作活得久的子进程必须关掉这个描述符。检查更新和下载核心不占锁，换核心时才占；安装和卸载会结束正在进行的下载 |
| `phase` | 一行 `状态\|开机后的秒数\|原因\|说明` |
| `task`、`job` | 页面最近一次操作的结果（一行 JSON）和它的进程号 |
| `log`、`log.gen` | 日志，每行 `时间戳<TAB>种类<TAB>文本`；超过 256 KiB 时留下最后 128 KiB，并把 `log.gen` 加 1 |
| `guard`、`core`、`core.exit` | 守护脚本和核心的进程号，核心的退出代码 |
| `config.json`、`plan` | 核心正在用的配置副本，以及从里面读出的包队列号和策略路由优先级 |
| `net`、`hooks` | 启动前的内核参数和策略路由；启动后应当一直存在的规则，重新加载以后仍以它为准 |
| `bin/` | 只给核心用的 `iptables` 和 `ip6tables` 包装 |
| `index`、`new.core`、`kept.core` | 验过签名的核心索引；正在下载的核心；下载好、等用户确认的核心，留 10 分钟 |

## 运行

状态有 `stopped`、`waiting`、`starting`、`running`、`retrying`、`gaveup` 和 `stopping`。`waiting` 的原因是 `wan` 或 `clock`；`gaveup` 的原因是 `config`、`start`、`try`、`conflict`、`kernel`、`no_core` 或 `no_config`。

守护脚本 `airbox_service run` 启动核心并等它退出。它把每次退出都当成故障：先撤掉规则、恢复内核参数，再隔 5、15、60、300 秒重试，连续 5 次失败就停手；运行满 10 分钟后次数清零；配置错误不重试。启动了 3 分钟还没完成的核心由它结束，同样算一次失败；等启动结果的操作都以它的判断为准。主动停止核心的一方先结束守护脚本，再结束核心。

核心自己会说启动完成。配置的日志级别藏起这句话时，包队列有了监听者、规则 5 秒没有变化就算完成；没有包队列的，活过 20 秒算完成。

| 入口 | 谁来调用 | 做什么 |
| --- | --- | --- |
| `start` | `init.d/S98airbox.sh`，WAN 连上时 | 启用时启动；运行中不做任何事，停手后重新尝试 |
| `start_nat` | `init.d/N98airbox.sh`，固件重建防火墙后 | 立即返回，在 2 秒和 10 秒后各核对一次规则 |
| `watch` | 每分钟的 `cru` 任务 `airbox` | 重新拉起消失的守护脚本，替换不响应的核心，补回缺失的规则 |
| `stop`、`restart` | 安装器和命令行 | 停止；重新启动 |

规则不全时向核心发 `SIGHUP`，让它重新加载。核心在重新加载途中再收到一次信号会直接退出，所以它一有反应就不再发，等它加载完。有反应是指包队列消失了，或者监听队列的套接字换了一个：加载得快时，队列只消失几十毫秒，不一定看得到。三次补不上，或者 2 分钟还没加载完，就重启核心。

核心在 mangle 表里的跳转排在最后一条恢复连接标记的规则后面，由 iptables 包装负责。Tailscale 会把连接标记的第 16 到 23 位恢复到包上，而 AiProtection 的流编号也写在连接标记里，编号过了 8192 就用到这几位。核心的规则排在前面时，它给包做的标记会被改掉，走代理的 UDP 从第二个包起就直接发往外网。

清理只动 `sing-box-` 开头的链、指向它们的跳转，以及优先级属于核心、启动前还不存在的策略路由和它们指向的路由表。有名字的路由表和其他规则也在用的路由表不清空。固件先清掉策略路由、核心随后才退出时，核心那张随机编号的路由表已经没有规则指着，所以编号大于 65535、没有规则指向的 `local` 路由表也一并清掉。

## 页面接口

页面用 `POST /_api/` 调用 `airbox_api`，`params` 的第一项是动作。软件中心运行 `airbox_api <请求号> <动作> …`，脚本把结果发到 `127.0.0.1:3030/_resp/<请求号>`。请求号是 1 到 15 位的数字，`0` 表示在终端里直接打印。httpdb 会丢弃空参数，需要占位时写 `-`。

名字用无填充的 base64url 编码。配置内容先经 `/_upload` 传成 `airbox-<数字>.up`，脚本立刻把它移进 `RUN`，用完删除。

| 动作 | 参数 | 结果 |
| --- | --- | --- |
| `poll` | `<log.gen>:<偏移>`，`0` 或 `1` | 见下文 |
| `add` | 名字、上传号 | `name` 是最终的名字，重名时带序号 |
| `copy` | 名字 | `name` 是副本的名字 |
| `rename` | 旧名字、新名字 | |
| `remove` | 名字 | |
| `read` | 名字 | `file` 是 `/_temp/` 下的临时文件名，15 秒后删除 |
| `channel` | 通道 | |
| `log_clear` | 无 | |
| `on`、`off`、`restart` | 无 | 任务 |
| `use` | 名字 | 任务 |
| `save` | 名字、上传号 | 任务，带 `saved` |
| `check` | 名字、上传号或 `-` | 任务；`-` 表示检查已保存的内容 |
| `core_check` | 通道、`lite` 或 `full` | 任务，带 `relation`、`core`、`edition`、`arch`、`size` |
| `core_update` | 通道、`lite` 或 `full`、可选的 `force` | 任务，途中带 `stage`、`size`、`done` |

成功时回复 `{"ok":true,…}`，失败时回复 `{"ok":false,"error":"<代码>"}`。代码有 `bad_request`、`bad_name`、`exists`、`not_found`、`in_use`、`too_big`、`too_many`、`no_space`、`no_upload` 和 `busy`；`busy` 表示页面的另一个操作还没结束。

`poll` 和别的动作可以同时进行，它读到的可能是动作开始之前的状态。页面在等 `poll` 的答案时，如果收到了某个动作的答案，就不采用这份 `poll`，马上再查一次。

耗时的操作先回复 `{"ok":true,"task":"<号>"}`，结果从 `poll` 的 `task` 里取：

| 字段 | 含义 |
| --- | --- |
| `id`、`kind`、`name` | 操作的号、动作、涉及的配置 |
| `state` | `running`、`ok` 或 `failed` |
| `message` | 核心的原话；路径换成配置的名字 |
| `row`、`column` | 原话里给出的位置 |
| `saved` | `save` 是否写进了文件。不在使用的配置即使没通过检查也会保存，这时 `state` 是 `ok`，`message` 是检查的结果 |
| `relation` | `same`、`newer`、`older`、`different` 或 `none` |
| `error` | 失败在哪一步：`check_failed` 是检查没通过，`start_failed` 是没能启动。`busy` 是等了 90 秒还没轮到。更换核心时还有：`offline`、`bad_signature`、`none`、`no_space`、`no_memory`、`cannot_run`、`rejected`。`no_space` 和 `no_memory` 的 `message` 是还差多少 KiB |

`poll` 的回复：

| 字段 | 含义 |
| --- | --- |
| `phase`、`reason`、`text`、`for` | 状态、原因、说明，以及持续了多少秒 |
| `enabled`、`memory`、`task` | 是否启用、核心占用的内存（KiB）、最近的操作 |
| `log` | `at` 是下次要带的位置，`text` 是新增的行，`reset` 为 `true` 时页面先清空已有的行 |
| `active`、`configs`、`core`、`channel`、`dpi` | 第二个参数为 `1` 时才有：选用的配置、全部配置、已装的核心、通道、AiProtection 是否开着 |

一次回复不超过 24 KiB，日志放不下时从最新的部分开始给。`poll` 和每分钟任务都不启动核心。

## 核心索引

索引是一个文本文件，最后一行是签名，覆盖它之前的全部内容：

```text
airbox-core-index 1
channel release -
channel rc -
channel beta 1.15.0-beta.4-r1
channel alpha 1.15.0-beta.4-r1
core 1.15.0-beta.4-r1 lite arm64 9363456 <sha256>
signature <base64>
```

- 签名是 ECDSA P-256 加 SHA-256，公钥是 [plugin/release.pem](plugin/release.pem)，由固件自带的 `openssl` 校验。
- 索引没有有效期，以前发布过的索引签名仍然有效。所以镜像出问题时，最多是看不到新版本，或者拿到一个旧版本，页面会标明它比现在的旧；没有发布过的核心不会被采用。
- 索引在 `core-feed/index.txt`，核心在 `core-v<编号>/airbox-core_<编号>_<版本>_<架构>`。先从 GitHub Release 下载，失败再用镜像 `https://sbcore.thetapilla.xyz/`，两边路径相同。每个来源先走 IPv4，连不上再走 IPv6：有的线路会掐断 IPv6 上的 HTTPS，而 curl 不会自己换。下载太慢或者超过 15 分钟就放弃。
- 每个核心 Release 里也有一份 `index.txt`，只列出它自己的核心，通道全部留空。打包时用它核对下载的预装核心。
- 新核心先下载到内存，核对大小和哈希，确认能运行，再用它检查现在的配置，然后才替换。存储放得下两份时，旧核心留在原处直到新核心启动成功；放不下时留在内存里，换的几秒里断电会丢失核心。核心文件不在时，`core/info` 不算数，页面显示没有安装，可以重新下载。

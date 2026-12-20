# 使用指南

这份指南介绍 Airbox 的安装、配置和日常维护。各版本的改动见[更新记录](../CHANGELOG.md)。

文中几个说法的含义：

| 说法 | 含义 |
| --- | --- |
| 核心 | 路由器上运行的 sing-box 程序。插件和核心分开更新。 |
| 配置 | sing-box 格式的 JSON 文件，接管哪些流量、怎么分流都由它决定。 |
| 直连 | 不走代理。配置里用 `"action": "bypass"` 放行的连接留在路由器内核，不经过核心。 |
| 撤掉规则 | 删除核心装上的防火墙规则和策略路由，恢复内核参数，流量按固件原来的方式走。 |

## 安装

### 安装前确认

- **固件**：带 Koolshare 软件中心。内核要支持 TUN、策略路由，以及 iptables 的 `addrtype`、`conntrack`、`connmark`、`mark` 匹配和 `NFQUEUE`、`CONNMARK`、`MARK`、`REDIRECT` 目标。安装器会逐项核对，缺哪项就写明哪项并停止。
- **内存**：运行时 lite 核心占用约 45 MiB，full 约多 18 MiB。
- **存储**：JFFS 要有足够的剩余空间，软件中心和安装器都会检查。

| 情况 | 平台安装包 | 通用安装包 |
| --- | --- | --- |
| 全新安装需要的剩余空间 | 12 MB | 21 MB |
| 装好后占用 | 约 10 MB | 约 10 MB |

空间不够时，安装会在替换任何文件之前停止。

### 选择安装包

安装包和机型的对应关系见 [README](../README.md#选择安装包)。拿不准就用通用包（`_universal`），它包含两种架构，安装时按内核选择。

文件名格式为 `airbox_<版本>_<平台>.tar.gz`，上传前不要改名。需要核对文件是否完整时，用同一目录里的 `SHA256SUMS`。

### 安装并启动

1. 在软件中心的「离线安装」页面上传安装包，等待安装完成。
2. 打开 Airbox 页面，点「上传配置」选一份配置，或者点「从示例新建」再修改。
3. 打开右上角的开关。几秒后状态变成「运行中」。

开关打开后，路由器每次开机、WAN 每次重连都会自动启动核心。启动前会等网络连通，再等路由器对好时间；时间一直对不好时，2 分钟后照常启动。

### 升级插件

同样在「离线安装」页面上传新的安装包，不需要先卸载。配置、选用的是哪一份、更新通道和已装的核心都保留；原来在运行的，升级后继续运行。

安装中途出错时，安装器会退回安装前的样子。已装的核心丢失或者在本机跑不起来时，才会用安装包里的那个补上。

### 卸载

1. 把要留的配置下载到电脑：在配置右边的「⋯」里点「下载」。**卸载会删除全部配置、核心和设置。**
2. 关掉 Airbox 页面右上角的开关。软件中心不卸载正在启用的插件。
3. 在软件中心卸载。

## 写配置

Airbox 只认 sing-box 格式的配置文件，完整的写法见 [sing-box 的配置文档](https://sing-box.sagernet.org/zh/configuration/)。手里只有订阅链接时，先用能生成 sing-box 配置的工具转换成文件再上传。

### 示例

「从示例新建」得到的就是下面这份。它只接管主局域网，名单里的网站和地址走代理，其余流量直连。

```jsonc
{
  "log": { "level": "info" },
  "dns": {
    "servers": [
      { "type": "https", "tag": "cn", "server": "223.5.5.5" },
      { "type": "fakeip", "tag": "fake", "inet4_range": "198.18.0.0/15" }
    ],
    "rules": [
      { "rule_set": "proxy-domains", "server": "fake" }
    ],
    "final": "cn"
  },
  "inbounds": [
    {
      "type": "tun",
      "address": ["172.19.0.1/30"],
      "auto_route": true,
      "auto_redirect": true,
      "include_interface": ["br0"],
      // 路由器开了 AiProtection 时需要这三行
      "auto_redirect_input_mark": "0x3",
      "auto_redirect_output_mark": "0x4",
      "auto_redirect_reset_mark": "0x5"
    }
  ],
  "outbounds": [
    { "type": "direct", "tag": "direct" },
    {
      "type": "vless",
      "tag": "proxy",
      "server": "example.com",
      "server_port": 443,
      "uuid": "00000000-0000-0000-0000-000000000000",
      "tls": { "enabled": true, "server_name": "example.com" }
    }
  ],
  "route": {
    "rules": [
      { "port": 53, "action": "hijack-dns" },
      { "ip_is_private": true, "action": "bypass" },
      { "rule_set": ["proxy-domains", "proxy-ips"], "outbound": "proxy" },
      { "network": ["tcp", "udp", "icmp"], "action": "bypass" } // 其余流量留在内核
    ],
    "rule_set": [
      { "type": "inline", "tag": "proxy-domains", "rules": [{ "domain_suffix": ["example.org"] }] },
      { "type": "inline", "tag": "proxy-ips", "rules": [{ "ip_cidr": ["203.0.113.0/24"] }] }
    ],
    "final": "direct",
    "auto_detect_interface": true,
    "default_domain_resolver": "cn"
  },
  "experimental": { "cache_file": { "enabled": true, "store_fakeip": true } }
}
```

照着改这几处就能用：

| 位置 | 改成什么 |
| --- | --- |
| `outbounds` 里的 `proxy` | 自己的代理服务器 |
| `rule_set` 里的 `proxy-domains` | 要走代理的域名 |
| `rule_set` 里的 `proxy-ips` | 要走代理的 IP 段 |
| `dns` 里的 `cn` | 直连时用的 DNS 服务器 |

名单很长时可以改用远程规则集，写法见 [sing-box 的规则集文档](https://sing-box.sagernet.org/zh/configuration/rule-set/)。

### 每一段的作用

- **`tun` 入站**决定接管谁。`include_interface` 写 `br0` 时只接管主局域网，访客网络和路由器自身的流量不受影响。`auto_redirect` 让核心用防火墙规则接管流量，直连流量才有可能留在内核。
- **DNS**：核心接管局域网设备的 DNS 查询，设备自己指定了别的 DNS 服务器也一样。`proxy-domains` 里的域名得到一个 `198.18.0.0/15` 里的假地址，设备访问假地址时，核心就知道它要去哪个域名；其余域名得到真实地址。
- **`bypass` 规则**决定什么留在内核。核心只在一条连接的第一个包问一次规则，判定为 `bypass` 以后，后面的包都由内核转发。只有 [`bypass`](https://sing-box.sagernet.org/zh/configuration/route/rule_action/#bypass) 有这个效果：写成 `"outbound": "direct"` 的连接虽然也不走代理，但仍然经过核心。
- **`cache_file`** 保存假地址和域名的对应关系。文件在存储里，重启路由器后还在。

配置里写相对路径的文件，例如缓存、规则集和 Dashboard，都落在 `/koolshare/airbox/work`。

### 页面上的提醒

配置能用，但效果多半和你想的不一样时，页面会在这份配置下面提醒。提醒不影响启动，插件也不会替你改。

**路由器开着 AiProtection，tun 里要加三行标记，否则直连 UDP 会逐包经过核心，端口转发会失效。**

AiProtection 会改写连接标记，只留下最低三位，而 sing-box 靠连接标记记住一条连接已经判过。把示例里 `auto_redirect_input_mark`、`auto_redirect_output_mark`、`auto_redirect_reset_mark` 三行照抄过来，标记就落在留得下的三位里。没开 AiProtection 时也可以写上。

**tun 没写 include_interface，会连路由器自己和访客网络一起接管。**

只想接管家里的设备时，写上 `"include_interface": ["br0"]`。

**tun 没开 auto_redirect，直连流量也会全部经过核心。**

写上 `"auto_redirect": true`。

**没有让内网地址走 bypass，访问其他网段和端口回流可能不通。**

在走代理的规则前面加一条 `{ "ip_is_private": true, "action": "bypass" }`。

**sniff 写在 bypass 前面，所有 TCP 连接都会先进核心。**

嗅探要先收下连接才能看到内容。要用 `sniff` 的话，把它放在 `bypass` 规则后面，或者只对要走代理的流量嗅探。

### 和其他插件一起用

- **代理插件**：fancyss、MC2 或 ShellCrash 正在运行时，Airbox 不启动，并写明是哪一个。两个插件同时接管流量会互相影响，先停用其中一个。
- **Tailscale**：示例配置不用改。默认走代理的配置，要给 Tailnet 的地址加一条 `{ "ip_cidr": ["100.64.0.0/10"], "action": "bypass" }`。
- **端口转发和端口回流**：靠上面那条内网地址的 `bypass` 规则正常工作。

## 管理配置

| 操作 | 说明 |
| --- | --- |
| 上传配置 | 可以一次选几份，也可以把文件拖到列表里。同名时自动加上序号。第一份会被自动选用。 |
| 切换 | 先让核心检查，没通过就继续用原来的；通过但启动不了，自动换回原来的。已停止时切换只是选用。 |
| 编辑 | 在页面里直接改。Ctrl+S 保存，右上角的按钮可以全屏。 |
| 检查 | 让核心检查编辑框里的内容，不保存。有错时跳到对应的行。 |
| 保存 / 保存并应用 | 使用中的配置要通过检查才会保存，保存后重启核心。没在使用的随时可以保存。 |
| 重命名、下载、复制一份、删除 | 在配置右边的「⋯」里。改名不重启核心，使用中的不能删除。 |

- 单份最大 1 MiB，最多 32 份。名字以 `.json` 或 `.jsonc` 结尾，最长 64 个字，不能以点开头，也不能有斜杠。配置里可以写 `//` 和 `/* */` 注释。
- 配置放在 `/koolshare/configs/airbox/`，一份一个文件。用 SSH 放进去的也会出现在列表里，点「切换」后使用。
- 核心读的是启动时复制的那一份。用 SSH 改了使用中的文件，要点「重启」才生效。

## 运行状态

| 状态 | 含义 |
| --- | --- |
| 运行中 | 核心正常工作，旁边是运行时间和占用的内存 |
| 正在等网络连通、正在等路由器对好时间 | 开机时等待，条件满足后自己启动 |
| 核心退出，正在重试 | 规则已经撤掉，上网不受影响，插件会自己再试 |
| 已停用代理 | 多次失败后停手，或者配置有问题。页面顶部写明原因，网络是固件默认的样子 |
| 已停止 | 开关是关着的 |

### 自动恢复

| 情况 | 处理 |
| --- | --- |
| 核心退出 | 马上撤掉规则，隔 5 秒、15 秒、1 分钟、5 分钟各重试一次，连续失败 5 次后停手。运行满 10 分钟，次数清零 |
| 配置写错，或者用了核心不再接受的旧写法 | 不重试，直接停手并显示核心给出的原因 |
| 核心启动了 3 分钟还没完成 | 例如下载远程规则集时卡住。结束核心，按退出处理。打开了 `cache_file` 时，已经下载好的规则集不用重新下载 |
| 核心不响应 | 每分钟检查一次，发现后结束核心，按退出处理 |
| 固件重建防火墙，或者清掉策略路由 | 让核心重新加载、装上规则；连续 3 次补不上，或者 2 分钟还没加载完，就重启核心 |

停手以后，处理好问题点「再试一次」，或者换一份配置。WAN 重连和重启路由器时也会再试。

### 日志

日志里带 `[Airbox]` 的是插件写的，其余是核心写的。详细程度由配置里的 `log.level` 决定；配置把日志写进文件或者关掉时，页面上就看不到核心的日志。

日志只保存在内存里，超过 256 KiB 时留下最新的一半，重启路由器后清空。要留下来的话点「下载」。

## 更换核心

页面最下面的「核心」一栏显示已装的核心。选好版本和更新通道，点「检查更新」，再点「下载并更换」。核心不会自动更新，升级插件也不会更换它。

| 版本 | 内容 |
| --- | --- |
| lite | 预装的版本，包含常用的代理协议 |
| full | 在 lite 之外加上 NaiveProxy、OpenVPN、OpenConnect、IKEv2 和 SSTP |

更新通道决定挑哪些版本，每个通道给出其中最新的一个。sing-box 1.15 之前的版本没有插件需要的功能，所以不提供；通道里还没有可用的版本时，页面会如实说明。

| 通道 | 范围 |
| --- | --- |
| Release | 正式版 |
| rc | 正式版和 rc |
| beta | 正式版、rc 和 beta |
| alpha | 全部 |

- 只要通道里的核心和已装的不同就可以更换。要换的更旧时，页面先提醒：旧核心可能不认配置里的新写法。
- 先从 GitHub 下载，失败时自动改用镜像。两边的文件都要通过签名和哈希校验。下载期间代理照常工作，页面上的其他操作要等它结束。
- 换之前先用新核心检查现在的配置。不接受时页面写出原因，可以选择仍然更换，改好配置后再启动。
- 新核心启动不了时，自动换回原来的。
- 存储放不下新旧两份核心时，旧的先留在内存里。换的这几秒里如果断电，核心会丢失。在这里重新下载，或者重新安装插件就能补上，配置不受影响。
- 核心的编号是 `<sing-box 版本>-r<构建号>`。同一个版本重新编译时，构建号加一。

## 命令行

```sh
/koolshare/scripts/airbox_service stop      # 停止核心，撤掉规则
/koolshare/scripts/airbox_service start     # 开关打开时启动
/koolshare/scripts/airbox_service restart   # 重启核心
```

`stop` 不改变页面上的开关，下次 WAN 重连或者重启路由器时会再启动。要一直停用，请关掉页面上的开关。

## 常见问题

### 某个网站没有按规则走代理

按域名写的规则靠 DNS 生效，核心要看得到设备的查询：

- 设备或浏览器开了加密 DNS（DoH、私人 DNS）时，核心看不到它在查什么。关掉它，或者给这些网站写按 IP 的规则。
- 刚改过配置时，设备可能还记着以前查到的地址。断开重连网络，或者等几分钟。
- 设备向路由器的 IPv6 地址查 DNS 时，见[已知限制](#已知限制)。

日志里能看到一条连接有没有进核心、从哪个出口出去。直连的连接留在内核，日志里没有它们。

### 检查通过，但启动失败

检查只看配置写得对不对，端口被占用、证书文件不存在这类问题要启动时才知道。页面顶部或者这份配置下面会写出核心给出的原因。

### 原因里写着 deprecated

配置用了 sing-box 快要删掉的旧写法，原因里会写出是哪一项。常见的有两个：规则集里的 `download_detour`，以及没有写 `route.default_domain_resolver`。按 sing-box 的[迁移指南](https://sing-box.sagernet.org/zh/migration/)改成新写法就能启动。

### 怎样用 Dashboard

在配置的 `experimental` 里写 [`clash_api`](https://sing-box.sagernet.org/zh/configuration/experimental/clash-api/)，填好 `external_controller` 和 `external_ui`，然后用浏览器打开 `http://<路由器地址>:<端口>/ui`。文件下载到 `/koolshare/airbox/work` 下面。请把监听地址写成路由器的局域网地址，并设置 `secret`。

### 关掉开关以后，个别网站打不开

设备可能还记着假地址（`198.18` 开头）。断开重连网络，或者等几分钟。

## 已知限制

- 设备向路由器的 IPv6 地址查 DNS 时，核心接管不到这些查询，设备得到的是真实地址。这时按域名写的规则对它不起作用，按 IP 写的仍然有效。
- 固件内核不提供查询连接属于哪个进程的功能，`process_name` 一类的规则不会匹配。
- 接管路由器自身的流量没有在真机上测试过。示例配置不接管它。
- 没有和固件的传统 QoS 一起测试过。它也用连接标记，可能互相影响。
- 真机只在 RT-AX86U Pro 上测试过，范围见[测试指南](TESTING.md#没有覆盖的范围)。

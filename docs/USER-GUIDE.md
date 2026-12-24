# 使用指南

安装包怎么选、怎么装，见 [README](../README.md#快速开始)。配置的完整写法见 [sing-box 的配置文档](https://sing-box.sagernet.org/zh/configuration/)。

## 安装、升级和卸载

- **空间和内存**：JFFS 至少要剩 12 MB，通用包要 21 MB，装好后占约 10 MB。运行时 lite 核心占用约 45 MiB 内存，full 再多约 18 MiB；检查配置的几秒里，还要临时再用这么多。空间不够或者内核缺功能时，安装器会写明原因并停止，不改动任何东西。
- **自动启动**：开关打开以后，每次开机和重新拨号都会自动启动。
- **升级**：直接上传新的安装包，不用先卸载。配置、设置和已装的核心都会保留，原来在运行的会继续运行。中途出错时退回原样。
- **卸载**：**会删除全部配置、核心和设置**，要留的配置先在「⋯」里下载。关掉开关以后才能卸载；提示有文件没能删除时，重启路由器再卸载一次。

## 写配置

手里只有订阅链接时，先用能生成 sing-box 配置的工具转换，再上传。

### 示例

「从示例新建」得到的就是这一份。它只接管主局域网，名单里的网站和地址走代理，其余直连。改这几处就能用：

| 位置 | 改成什么 |
| --- | --- |
| `outbounds` 里的 `proxy` | 自己的代理服务器 |
| `rule_set` 里的 `proxy-domains` | 要走代理的域名 |
| `rule_set` 里的 `proxy-ips` | 要走代理的 IP 段 |
| `dns` 里的 `cn` | 直连时用的 DNS 服务器 |

<details>
<summary>完整的示例</summary>

```jsonc
{
  "log": { "level": "info" },
  "dns": {
    "servers": [
      { "type": "https", "tag": "cn", "server": "223.5.5.5" },
      { "type": "fakeip", "tag": "fake", "inet4_range": "198.19.0.0/16" }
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

</details>

### 需要注意

- **直连用 `bypass`**：判定为 [`bypass`](https://sing-box.sagernet.org/zh/configuration/route/rule_action/#bypass) 的连接由内核转发，不经过核心。写成 `"outbound": "direct"` 的也不走代理，但每个包都要经过核心。
- **fakeip 用 `198.19` 开头的地址**：手机和电脑上的代理软件多半用 `198.18` 开头的，分开才不会混。
- **接管 IPv6**：示例只接管 IPv4。要连 IPv6 一起接管，先在固件里打开 IPv6，再给 `address` 加一个 IPv6 地址，例如 `fdfe:dcba:9876::1/126`。固件关着 IPv6 时，这样写启动不了。
- **相对路径**：缓存、规则集和 Dashboard 的文件都放在 `/koolshare/airbox/work`。

配置能用、但效果多半和你想的不一样时，页面会在这份配置下面提醒，不影响启动。

### 三行标记怎么写

sing-box、固件的 QoS 和 AiProtection 的引擎都要用连接标记。tun 里 `auto_redirect_input_mark`、`auto_redirect_output_mark`、`auto_redirect_reset_mark` 这三行怎么写，要看路由器开着什么：

| 固件的 QoS 类型 | 引擎 | 三行标记 | 预期行为 |
| --- | --- | --- | --- |
| 关、智能场景加速、带宽限制、Cake | 开 | 照示例写，不能省 | 分流正常，直连的连接只问核心一次，之后留在内核 |
| 关、带宽限制、Cake | 关 | 可写可不写 | 同上 |
| HW AQM | 开 | 照示例写，不能省 | 同上，上传都归 AQM 管 |
| HW AQM | 关 | 可写可不写 | 同上，上传都归 AQM 管 |
| 传统带宽管理 | 关 | 依次写 `0x3000`、`0x4000`、`0x5000` | 分流正常，固件的优先级照常起作用 |
| 传统带宽管理 | 开 | 不支持 | 有的连接会不通，要关掉其中一个 |

- **引擎**：AiProtection、流量分析、网页浏览历史、网页与 Apps 过滤、智能场景加速共用同一个，开着任意一项就算开，要关就得全关。引擎开着却没写这三行，直连 UDP 会逐包经过核心，端口转发会失效。
- **传统带宽管理**：页面提醒里叫传统 QoS。走代理的流量按路由器到代理服务器的那条连接定优先级；想单独定，就在固件的 QoS 页面给代理服务器的端口加一条规则。
- **带宽限制**：被限速的设备走代理的 UDP 不通，换标记也没用。

以后打开或关掉这些功能，标记也要跟着改。对不上时，页面会提醒。

### 让路由器自己也按配置走

在 `include_interface` 里加上 `lo`，写成 `["br0", "lo"]`。需要注意：

- 开着访客网络时，把它的网桥也写进去，名字用 `brctl show` 查。不然访客会从路由器拿到 fakeip 的假地址，打不开名单里的网站。
- DNS 服务器不要用 `local` 类型。它问的是路由器自己，会绕回核心。
- 「双向 IPS」关着、引擎却因为别的功能开着时，路由器自己走代理的 IPv6 TCP 连不上。

只想让个别程序走代理的话，加一个监听 `127.0.0.1` 的 `mixed` 入站更省事。

## 管理配置

- 切换配置、保存使用中的配置，都要先通过核心的检查，没通过就继续用原来的。切换以后启动不了，也会自动换回原来的。
- 单份最大 1 MiB，最多 32 份。
- 配置放在 `/koolshare/configs/airbox/`，用 SSH 放进去的也会出现在列表里。用 SSH 改了使用中的那份，要点「重启」才生效。

## 运行和恢复

核心异常退出时，插件马上撤掉规则，网络回到固件默认，再自动重试；连续失败 5 次就停手。配置有问题时不重试，直接停手。原因写在页面顶部，处理好以后点「再试一次」；重新拨号或者重启路由器时也会再试。

固件重建防火墙，或者别的插件误删了规则，插件会自己补回。核心没有响应时，插件会重启它。

页面上写着「有规则没能撤掉」时，重启路由器就能清除。

日志只保存在内存里，重启路由器后清空，要留下来就点「下载」。核心写得多细，由配置里的 `log.level` 决定。直连的连接留在内核，日志里没有它们。

## 更换核心

在页面最下面选版本和更新通道，点「检查更新」。full 比 lite 多了 NaiveProxy、OpenVPN、OpenConnect、IKEv2 和 SSTP。核心不会自动更新，升级插件也不会换掉它。1.15 之前的版本缺少插件需要的功能，所以不提供。

- 先从 GitHub 下载，失败时改用镜像，两边的文件都要通过签名和哈希校验。空闲内存要有约 57 MiB，full 约 80 MiB。
- 换之前先用新核心检查现在的配置。换上以后启动不了，会自动换回原来的。
- 存储放不下两份核心时，更换的那几秒如果断电，核心会丢失。重新下载或者重新安装插件就能补上，配置不受影响。

## 命令行

```sh
/koolshare/scripts/airbox_service stop      # 停止核心，撤掉规则
/koolshare/scripts/airbox_service start
/koolshare/scripts/airbox_service restart
```

它们不改变页面上的开关。`stop` 以后，重新拨号或者重启路由器时会再启动；开关关着时，`start` 和 `restart` 都不启动核心。

## 常见问题

- **按域名写的规则没生效**：核心要看得到设备的 DNS 查询。设备或浏览器开着加密 DNS（DoH、私人 DNS）时，关掉它，或者给这些网站写按 IP 的规则。刚改过配置的话，让设备断开重连一次，它可能还记着以前的地址。
- **关掉开关以后，个别网站打不开**：设备还记着 fakeip 给的假地址。断开重连网络，或者等几分钟。
- **日志里反复出现 `missing fakeip record`**：有设备在连一个不是路由器发出的假地址，多半是它自己的代理软件给的。把两边的 fakeip 换到不同的网段就好。

## 已知限制

- tun 只有 IPv4 地址时，设备向路由器的 IPv6 地址查的 DNS，核心接管不到，按域名写的规则对它不起作用。给 `address` 加一个 IPv6 地址就能接管。
- 固件内核不提供查询连接属于哪个进程的功能，`process_name` 一类的规则不会匹配。

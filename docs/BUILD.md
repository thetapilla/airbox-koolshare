# 构建与发布

本文写给插件和核心的维护者。运行时的约定见[架构与接口约定](../CONTRACT.md)，测试范围见[测试指南](TESTING.md)。

## 环境与版本

需要 Python 3.12 或更新版本和 Docker；跑页面测试还需要 Node.js 24 和 Chrome。核心在 ARM64 容器里编译，主机不是 ARM64 时，Docker 要有对应的 QEMU/binfmt 支持；跑 32 位核心的检查也一样。

| 文件 | 作用 |
| --- | --- |
| [VERSION](../VERSION) | 插件版本 |
| [tools/bundled_core.json](../tools/bundled_core.json) | 安装包预装的核心：版本、构建号和版本类型，与插件版本分开指定 |
| [tools/core_recipe.json](../tools/core_recipe.json) | 核心的编译配方：构建号、编译标签、编译容器的摘要、大小上限 |
| [tools/images/](../tools/images) | 测试和编译用的容器。镜像以目录内容的哈希命名，改动后由 [Container images](../.github/workflows/images.yml) 发布到 GHCR |

## 编译核心

```sh
python3 tools/core_build.py                                  # 预装版本的四个核心
python3 tools/core_build.py --edition lite --arch arm64      # 只编译一个
python3 tools/smoke_core.py                                  # 运行编译好的核心
```

产物在 `build/cores/<编号>/<版本>/<架构>/`：`sing-box` 是压缩好的核心，`build.json` 记录源码提交、Go 版本、编译标签、大小和哈希。

| 版本 | 编译标签 |
| --- | --- |
| lite | `with_quic`、`with_dhcp`、`with_wireguard`、`with_utls`、`with_clash_api`、`badlinkname`、`tfogo_checklinkname0` |
| full | `with_naive_outbound`、`with_openvpn`、`with_openconnect`、`with_ikev2`、`with_sstp`、`with_musl`（在 lite 之外加上的） |

- 源码按版本标签对应的提交下载，不做改动。Go 版本取上游 `build.yml` 里写的那个，链接参数原样使用上游的 `release/LDFLAGS`。
- 上游的标签里出现配方没有提到的新标签时给出警告，编译继续。要不要加进配方由维护者决定。
- lite 用纯 Go 编译。full 在配方锁定的容器里用 clang 静态链接上游现成的 cronet 库。
- 用 UPX `--best --lzma` 压缩，超过配方里的大小上限时失败。
- 同样的输入编译出来的文件逐字节相同。

已经发布的核心不再改动。同一个 sing-box 版本要重新编译时，先把配方里的 `build` 加一。

改了编译容器时，推送后等镜像发布完，把新的摘要写进配方的 `builder`，再重新编译并通过冒烟测试。

## 构建安装包

```sh
python3 tools/core_build.py --edition lite
python3 tools/package.py
```

安装包写到仓库旁边的 `../dist/`：

```text
airbox_<VERSION>_hnd.tar.gz
airbox_<VERSION>_hnd64.tar.gz
airbox_<VERSION>_ipq32.tar.gz
airbox_<VERSION>_mtk.tar.gz
airbox_<VERSION>_qca.tar.gz
airbox_<VERSION>_universal.tar.gz
SHA256SUMS
```

- 预装的核心优先用 `build/cores` 里编译好的；没有编译过时，从对应的核心 Release 下载，验证签名和哈希后使用。
- 页面的脚本和样式按内容哈希命名，重新打包后浏览器不会用到旧文件。
- 同样的输入打出来的包逐字节相同。

## 签名

核心索引用 ECDSA P-256 签名，公钥是 [plugin/release.pem](../plugin/release.pem)，随插件安装。私钥在 GitHub 的 `core-release` 环境里，变量名是 `SIGNING_KEY`。本地需要签名时放在 `.secrets/release.key`，这个目录不进仓库。

换密钥以后，已经装好的插件不再认新的索引。步骤：

1. 生成新的密钥对，公钥换进 `plugin/release.pem`，私钥换进 `core-release` 环境的 `SIGNING_KEY`。
2. 把配方里的 `build` 加一。`tools/bundled_core.json` 里的预装核心换成某个通道现在提供的版本，`build` 和配方一致：Core release 只编译通道选中的版本，预装的版本已经没有通道选它时，就不会有新编号的 Release，打包时下载不到。旧的核心 Release 和索引是旧密钥签的，换了编号才会重新编译、用新密钥签名；测试用自己的一个版本和配方里的编号，不用改。
3. 删掉 `core-feed` 这个 Release，再手动运行一次 Core release。期间路由器改用镜像上的旧索引。
4. 发布带新公钥的插件版本。旧版本的插件从此只会说新索引没有通过签名校验。

已经发布的核心编号不能换内容：某个核心的 Release 丢了，但现在的索引还列着它时，重新编译出来的文件必须和索引里的一样，否则要先把 `build` 加一。

## 核心发布

[Core release](../.github/workflows/core-release.yml) 每天运行一次，也可以手动运行：

1. **计划**：列出上游的版本，算出四个通道各要哪一个，找出还没发布过的。
2. **编译**：每个版本、类型和架构各用一台跑机。
3. **检查**：冒烟测试、用新核心跑的网络实验、整套插件检查同时进行，全部通过才继续。
4. **发布**：一个版本的四个核心必须来自同一个上游提交和同一个 Go 版本。先建 `core-v<编号>` 草稿并上传，下载回来核对后公开，再从公开地址核对一遍，最后更新 `core-feed` 里的索引。以前发布的核心要写进新索引时，也先从公开地址下载核对。签名都先用插件里的公钥验证，密钥不对就什么都不公开。
5. **镜像**：把索引列出的核心传到 Cloudflare R2 的 `airbox-core` 桶，再传索引，最后删除索引没有提到的文件。已有的核心按内容核对，不对就重新上传。索引刚更新时，GitHub 的公开地址可能还会给旧的，所以镜像任务按哈希等这次的索引出现；10 分钟还没等到就失败，镜像保持原样。

计划记下做计划时索引的哈希。发布前索引已经变了、又不是这份计划的结果时，说明有更新的计划发布过，这份就不再执行，免得把通道退回去；下一次运行重新计划。重新运行旧提交的工作流时，它的配方构建号可能比已经发布的旧，计划会把通道退回同一版本的旧构建号，这样的计划也不执行。更新索引之前的任何一步失败，路由器看到的仍是旧索引。更新索引时，GitHub 先删掉旧文件再传新的；刚好断在这两步之间的话，路由器改用镜像上的旧索引，下一次运行会补上。

没有新版本时只核对镜像，缺什么补什么。镜像失败不影响已经发布的核心，重新运行一次即可。核心的 Release 丢了，下一次运行会重新编译并发布。

`core-release` 环境只允许 `main` 分支使用，发布和镜像两个任务才读得到里面的密钥：

| 名称 | 内容 |
| --- | --- |
| `SIGNING_KEY` | 签名私钥，PEM 格式 |
| `R2_ACCOUNT_ID` | Cloudflare 账户 ID |
| `R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY` | 只能读写 `airbox-core` 桶的 R2 令牌 |

每个核心 Release 有四个核心、`SHA256SUMS`、`build-metadata.json` 和一份只列出它们的签名索引 `index.txt`。「Latest」留给插件安装包。

## 发布插件

1. 把 `tools/bundled_core.json` 改成要预装的核心，它必须已经发布。
2. 更新 `VERSION` 和 [更新记录](../CHANGELOG.md)。
3. 跑完[测试指南](TESTING.md#自动化检查)里的检查，在真机上按[设备验证](TESTING.md#设备验证)走一遍。
4. 运行 `python3 tools/package.py`，用 `../dist/` 里的安装包和 `SHA256SUMS` 建 Release 草稿：标签 `v<VERSION>`，标题只写版本号，正文取更新记录里的这一节，末尾加一段安装包说明。
5. 下载草稿的附件，用 `SHA256SUMS` 核对。Plugin checks 通过以后再公开，并设为「Latest」。

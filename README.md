# PVE 网速管家 · PVE NetLimit 0.1.1

安装在 PVE 9.2.2 节点上的局域网管理工具。每张网卡可分别填写上传和下载上限，单位为 Mbps，留空表示不限速。策略按 VMID、网卡编号和 MAC 绑定，存储在本机。规则覆盖虚拟机网卡经过 TAP 的流量，包括同网桥互传。

首版范围为单节点、QEMU 虚拟机和 Linux Bridge。需要在目标 PVE 节点验证，建议先使用一台测试 VM 和一张测试网卡。

## 安装

`0.1.1` 修复了 `0.1.0` 缺少安装目录条目造成的 `dpkg` 解包失败。已遇到该错误时，直接使用新版安装包重装即可。

### 从网页 Shell 安装

如果 PVE 访问不到 GitHub，请在电脑上下载[网页 Shell 安装文本](packages/PVE-NetLimit-0.1.1-Shell-Install.txt)，打开后复制全文，并粘贴到 PVE 节点的 Shell。脚本会还原并校验内嵌的安装包，再调用 `apt` 安装。

### PVE Shell 下载

以 root 登录 PVE Shell。下载成功且 SHA-256 校验通过后才执行安装。

```sh
cd /root &&
curl -fL --connect-timeout 15 --max-time 90 -o pve-netlimit_0.1.1_all.deb https://raw.githubusercontent.com/xuwenju2019-ui/pve-netlimit/main/packages/pve-netlimit_0.1.1_all.deb &&
printf '%s\n' '82a2eccb28866f37da3f0d566d1b3f73ab1769ea308887e15324754d7365b179  pve-netlimit_0.1.1_all.deb' | sha256sum -c - &&
apt install ./pve-netlimit_0.1.1_all.deb
```

### 用局域网传输安装包

如果 PVE 无法连接 GitHub 下载域名，在 Windows 电脑用浏览器打开[安装包](packages/pve-netlimit_0.1.1_all.deb)，点击 Download raw file。以下示例假设文件保存在 Windows「下载」文件夹，PVE 已启用 SSH。将 `192.168.1.10` 替换为 PVE 节点的内网管理 IPv4。

```powershell
scp "$env:USERPROFILE\Downloads\pve-netlimit_0.1.1_all.deb" root@192.168.1.10:/root/
```

回到 PVE Shell 执行。

```sh
cd /root &&
printf '%s\n' '82a2eccb28866f37da3f0d566d1b3f73ab1769ea308887e15324754d7365b179  pve-netlimit_0.1.1_all.deb' | sha256sum -c - &&
apt install ./pve-netlimit_0.1.1_all.deb
```

### 启用管理页和顶栏按钮

安装完成后，将示例地址替换为节点实际使用的内网管理 IPv4。

```sh
pve-netlimit setup 192.168.1.10
pve-netlimit password
pve-netlimit toolbar enable
```

在同一局域网打开 HTTPS 的节点地址及 8443 端口，例如 https://192.168.1.10:8443/。使用用户名 admin 和上一步取得的专用密码登录。安装命令生成包含管理 IP 的自签名证书，可在客户端信任该证书。界面监听所选管理 IP，按需在节点防火墙允许管理电脑访问 TCP 8443。

强制刷新 PVE 的 8006 页面后，右上角账号菜单旁应出现蓝底白字的「网卡限速」。入口修改 PVE 打包后的 JavaScript 文件，只在 9.2.2 且工具栏位置匹配时启用。PVE 升级可能覆盖入口，届时仍可直接打开 8443 页面。执行下列命令可撤销入口，再强制刷新页面。

```sh
pve-netlimit toolbar disable
```

## 验收

1. 为测试 VM 的一张网卡填入上传 20、下载 100，确认页面显示“已生效”。
2. 从 VM 用 iperf3 对另一台可达机器分别进行正向和反向测试。正向对应 VM 上传，反向对应 VM 下载。多跑几轮，观察稳态吞吐与设置是否接近。
3. 将上传留空并保存，再分别测速。重启测试 VM，确认界面重新显示“已生效”。
4. 有原生限速的网卡会显示“PVE 原生限速”。如果要改由本工具管理，请先在 PVE 中清除该网卡的原生速率限制。
5. 如果看到“规则冲突”或“应用失败”，查看对应行详情以及服务日志。

```sh
systemctl status pve-netlimit-agent.service pve-netlimit-web.service
journalctl -u pve-netlimit-agent.service -u pve-netlimit-web.service -n 100
```

## 卸载

```sh
apt remove pve-netlimit
```

卸载会停止服务，尝试移除可确认归属的本工具流控规则并撤销入口。配置和策略会保留，以便恢复安装。如清理遇到归属变化或队列冲突，卸载会停下来并报告错误。先处理冲突，再重试。

## 从源码打包

在源码目录运行 python3 build.py。上传方向使用 IFB 和 TBF，下载方向使用 TAP 出口 TBF。网络权限由本机代理持有，HTTPS 服务通过 Unix 套接字和代理通信。

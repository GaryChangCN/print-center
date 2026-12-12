# 手机原生打印：部署、验证与回滚

## 为什么仅更新旧镜像不够

旧部署只有 Web `3100:3000`；CUPS虽在容器内监听631，但手机连不到。bridge内的mDNS也不自动穿透到LAN。新版必须**同步一次Compose**：

```text
浏览器 ── NAS:3100 ── bridge print-center:3000
手机IPP ─ NAS LAN IP:631 ─ bridge print-center:631 ─ USB打印机
手机发现 ← LAN UDP5353 ← host-network discovery（无USB/无宿主DBus/无Docker socket）
```

主服务仍是桥接，可保留NAS的Web反代。只有发现服务进入宿主网络发送mDNS，它以非root UID65534运行、cap_drop ALL，不获得USB或文件存储权限。局域网发现和IPP不是公网HTTPS网页代理能替代的。

## 一次迁移

1. 先让正在处理/排队的打印和扫描任务结束，再备份现有Compose以及 `cups`、`data` 目录。这里保留的是打印机队列配置、驱动与应用数据；旧部署没有持久化 `/var/spool/cups`，不能承诺未完成作业跨容器重建保留。只读备份不要删除/移动原目录。`cups/printers.conf`可能含设备/认证信息，备份不要上传GitHub。
2. 使用仓库 [docker-compose.yml](../docker-compose.yml)，本地环境变量至少设置：
   ```dotenv
   NAS_LAN_IP=192.0.2.10
   PRINT_DATA_DIR=/actual/path/to/existing/data
   CUPS_CONFIG_DIR=/actual/path/to/existing/cups
   MDNS_SERVICE_NAME=Print Center Printer
   PRINT_CENTER_IMAGE=ghcr.io/garychangcn/print-center:latest
   ```
   `192.0.2.10`仅为文档示例，必须换NAS物理LAN IPv4，不是Docker桥接地址。沿用已有绝对数据路径，不能因换目录意外创建空卷。
3. 确认该LAN地址的TCP631空闲；NAS防火墙应允许手机所在可信LAN到631，并允许同网段UDP5353 multicast。不要关闭整个防火墙。
4. 在NAS官方Docker控制台应用新Compose并更新两个服务，或在项目目录运行：
   ```sh
   docker compose config --quiet
   docker compose pull
   docker compose up -d
   ```
5. 两个服务均应healthy。打印队列原DeviceURI、PPD及默认设置保留，仅将指定队列设置shared；原有cupds配置留在持久卷，实际运行listener/policy从镜像生成到/run，不覆盖持久配置。

以后普通镜像更新无需反复改Compose。Web仍为3100，IPP为631；禁止将631/5353映射到公网。

## 协议及能力

发现服务每7秒查询指定队列的真实IPP属性，生成 `_ipp._tcp.local.` 以及 AirPrint `_universal._sub._ipp._tcp.local.` 子类型。SRV指向NAS的LAN IP与631，`rp=printers/<queue>`。PDF/URF/PWG-Raster、颜色、双面等TXT只取实时队列能力，不硬编码不存在的彩色或URF参数。

队列缺失、未共享、stopped、CUPS不可达时撤销记录；SIGTERM发送goodbye。discovery崩溃由Docker重启，健康检查也会显示异常，不用Web页面正常掩盖广播故障。

CUPS已支持的格式不会因为广播而突然获得：例如raw-only队列必须先安装正确驱动/过滤器。老款Brother用brlaser队列，现有PPD会保留。未知新设备不会随便套用第一个驱动；按 `PRINTER_DEVICE_URI`/`PRINTER_DRIVER`显式配置。

## 手机端

- **iPhone/iPad**：与NAS在同一个可互通LAN，打开支持打印的App→分享→打印→选择 `Print Center Printer`。AirPrint扫描不是先配对蓝牙。
- **Android**：启用系统默认打印服务或Mopria兼容打印服务，再在支持打印的App里选择该打印机。不同厂商设置名称不同。
- **鸿蒙**：系统/应用需要支持局域网IPP/AirPrint发现；不同版本入口不同。某些App没有系统打印菜单不属于NAS广播故障。
- 手机在访客Wi-Fi、开启AP隔离、跨VLAN、只用蜂窝/VPN或路由器拦多播时不会自动发现；同一Wi-Fi名称不保证同广播域。跨网段应在路由器正确配置mDNS反射器，不能靠Docker重启解决。

手动IPP地址（兼容客户端）：

```text
ipp://<NAS-LAN-IP>:631/printers/<PRINTER_NAME>
```

## 旧广播兼容

如果NAS曾有静态Avahi广播指向另一个已停用端口，新discovery会使用不同实例名以免混淆。不需要停止NAS现有Avahi、Samba、设备发现等服务。

设备维护者可以给旧端口增加到同一CUPS631的兼容映射（只在确认端口空闲且旧记录确实属于本机后），或有权限时单独移除旧静态打印记录。不要删除整个 `/etc/avahi/services` 或停止NAS广播。旧记录TXT可能不准，优先选新 `Print Center Printer`。

## 只读诊断（不会出纸）

```sh
docker compose ps
docker compose logs --tail=50 discovery
docker compose exec print-center lpstat -h 127.0.0.1:631 -p -d
docker compose exec discovery python3 /opt/print-center/discovery.py --once
docker compose exec print-center ipptool -tv -V 2.0 \
  ipp://127.0.0.1:631/printers/YOUR_QUEUE \
  /usr/share/cups/ipptool/get-printer-attributes.test
```

注意环境变量 `CUPS_SERVER=http://...` 是Web应用用的，CUPS CLI不接受URL格式，因此上述CLI显式传 `-h 127.0.0.1:631`。此前单凭`lpstat`显示Scheduler not running不能据此断言cupsd没运行。

LAN另一台Linux/macOS设备可用 `avahi-browse -rt _ipp._tcp` / `dns-sd -B _ipp._tcp` 检查服务地址/端口，然后读取实际URI属性。没有发真实Print-Job就不能宣称已实际出纸。CUPS历史任务记录也不等于本轮验收成功。

## 数据、安全与权限

- 631只供可信LAN打印；WebUI现有上传打印操作同样只能放可信网络/已有NAS认证反代后。
- 远程CUPS管理路径被限制；普通打印和能力查询不需要新增账号，以兼容手机系统打印。
- USB bus映射及189:*规则支持重枚举，但会接触所有USB设备。rootless或NAS额外安全限制需单独验证，不自动启用privileged。
- mDNS广播本来会公开打印机名称和能力给LAN；不要放隐私信息到printer-info/location。
- 系统IPP任务由CUPS管理，**不会自动出现在Web应用自己的SQLite历史记录里**。Web应用的扫描/打印锁也不拦系统IPP直接来的任务；进行扫描时避免从手机同时打印。

## 回滚

先停止新增的discovery（让它发goodbye），再恢复部署前备份的Compose及旧镜像摘要，使用原有cups/data路径重建主服务。不要执行`down -v`或删除持久卷。新版只改变指定队列的shared标志，未替换其PPD/设备地址/默认选项；如需逐字还原配置，应在cupsd停止后恢复备份cups目录。

## 自动验证范围

CI在原生AMD64/ARM64机器上构建；测试临时CUPS、无硬件的brlaser队列、IPP属性和Validate-Job、DNS-SD主类型及AirPrint子类型、记录指向可达地址、共享撤销与重启。测试不连接真实USB，也不实际出纸。真实iPhone/Android/鸿蒙选择界面和最终出纸由用户在设备上验收。

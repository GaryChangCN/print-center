# Print Center 验证记录

## 网页指定页码修复（当前发布）

- 成功工作流：[48979266694](https://github.com/GaryChangCN/print-center/actions/runs/48979266694)
- 镜像源码提交：`f494d0dd9d31ed65315f6c06491dc36b60cd9460`，短版本 `f494d0d`。
- AMD64/ARM64均通过22项页码/真实PDF提取单元测试、15项真实路由与IPP捕获集成测试（含父测试）、原有57项发现单测及完整CUPS/AirPrint生命周期烟测。
- 集成测试覆盖单页、区间、多段重复、原始页码奇偶交集、全部页、历史重打、multipart上传、非法输入不排队。捕获实际提交的PDF，逐页尺寸核对源页身份，不只检查参数文字。
- Print-Job仅发送到测试进程自己监听的loopback捕获服务器，不连接真实打印机；真实CUPS只做能力查询/Validate-Job。
- NAS国内代理`latest`返回的manifest已核验与官方发布完全一致，包含两平台：

```text
ghcr.io/garychangcn/print-center@sha256:bbe390d5cee2a489e0b39c74d411e603bf482f71a0e0c7d6020c51cd8af0c0eb
```

这次不需要修改Compose；更新镜像、重建项目并刷新网页即可。生产NAS未被本轮自动重启或发起打印。详见[页码修复说明](page-selection.md)。

## 原生打印发现修复发布（历史记录）

- 通过的工作流：[48947510196](https://github.com/GaryChangCN/print-center/actions/runs/48947510196)
- 镜像源码提交：`8e2883d79d9e402ea0a7c8d005a74c20c03cdff0`
- `latest`、`8e2883d`、`sha-8e2883d79d9e402ea0a7c8d005a74c20c03cdff0` 均由同次测试后发布。
- 匿名从NAS网络获取manifest成功，包含 `linux/amd64` 与 `linux/arm64`，内容SHA与registry响应一致：

```text
ghcr.io/garychangcn/print-center@sha256:90b08d5fd946f1c5c67334f92acd20b793e7809fcc59462a7331815a462d3b51
```

本次未自动更新生产打印容器。已有配置和CUPS目录已私有备份；部署需按 [手机打印指南](mobile-printing.md) 同步一次完整Compose，而不是只拉取镜像。

## 实际执行而非仅配置示例

原生AMD64、ARM64 GitHub runner分别构建、加载镜像并执行：

| 检查 | 结果 |
| --- | --- |
| 发现与IPP单元测试 | 57项通过；多值属性、真实能力、TXT长度、子类型同名PTR、故障撤销等 |
| CUPS + Web健康 | 两进程真实启动并健康；Web /api/version与/api/status可读 |
| 队列 | 使用镜像中实际存在的brlaser DCP-1600 PPD创建虚拟测试队列 |
| IPP 2.0属性 | 原生ipptool Get-Printer-Attributes通过，包含PDF、URF、PWG-Raster、共享属性 |
| Validate-Job | PDF、URF、PWG-Raster三种格式均成功；没有提交Print-Job |
| 重启 | Docker restart后同一队列与Web恢复，证明ServerRoot位于持久配置路径 |
| DNS-SD主类型 | 独立容器浏览 `_ipp._tcp.local.` 成功 |
| AirPrint子类型 | `_universal._sub._ipp._tcp.local.` PTR指向同一个标准实例名，非伪造后缀实例 |
| 地址与能力 | SRV端口631、A记录与测试主机实际地址一致，rp准确；TXT 8种真实格式，URF完整6值 |
| 服务可达 | 观察者从已发现的地址/端口直接用IPP再次查询，看到33种格式和IPP1.0/1.1/2.0/2.1 |
| 撤销 | 观察者先看到服务，停止广播容器后实际收到移除/goodbye，测试通过 |
| 最小权限 | 广播角色非root、只读根、cap_drop ALL，无USB/DBus/Docker socket/文档挂载 |

此外，新IPP解析器已在现有NAS CUPS队列上做只读查询，正确读取PDF/URF/PWG-Raster、单色单面与完整URF，不使用设备序列号生成广告。NAS的5353端口允许SO_REUSEADDR及多播加入；现有Avahi不必关闭。

## 测试发现并修复的真实问题

1. Debian12的brlaser型号名是DCP-1600系列，测试不再假设一定存在1610命名。
2. 指定 `/run/.../cupsd.conf` 会改变CUPS推断的ServerRoot，重启测试暴露队列丢失；现用运行时cups-files.conf显式指定 `/etc/cups`，不覆盖用户原文件，重启测试通过。
3. python-zeroconf没有假设中的`subtypes=`参数；实现用两套独立registry发布规范的同名base/subtype记录，并由真实多播观察者验证。

## 尚不能声称已经完成的项目

- 生产NAS尚未应用新版Compose与镜像，手机此刻仍可能看到旧服务状态。
- iPhone、Android、鸿蒙系统选择界面和真实出纸未在本轮远程自动测试；需要用户更新后各自验证。
- 没有发真实打印作业，没有读取/上传用户文档，没有改动NAS的系统Avahi配置或其他容器。
- 如手机在访客网络、AP隔离或不同VLAN，路由器仍需正确允许局域网多播；镜像不能消除网络隔离。

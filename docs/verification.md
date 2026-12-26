# 验证范围

公开仓库保留可复现的测试程序、构建检查和浏览器夹具。真实主机的验收报告、实例标识、数据统计及迁移备份不作为公开源码发布。

本项目包含 Debian 原生安装/升级/回退、DNS 协议查询、配置历史及条件写入、缓存保留与故障回退测试。执行方式见[开发说明](../integrated/README.md)，安装和兼容性要求见[原生部署说明](lovestdns-native-deployment.md)。一次部署的成功不代替其他架构、网络、旧数据版本和长期负载验证。


## 回归与基准

在项目根目录运行以下命令。冷热缓存基准使用回环端口、独立 MosDNS 进程和合成上游，查询统计基准使用临时 SQLite。两者都不读取正在使用的实例。

```sh
python -m pytest scripts/tests/test_native_rule_updates.py integrated/tests/test_query_records.py -q
python packaging/components/mosdns_filter.py --output .build/mosdns-filter
python scripts/test-dns-filter.py --mosdns .build/mosdns-filter/mosdns-filter --benchmark-cache --queries 1000
python scripts/benchmark-query-analytics.py
```

冷热样本分别统计唯一域名和预热域名的 P95、P99，同时核对模拟上游收包数量。统计基准交替查询 1 小时与 24 小时窗口，记录耗时、写入丢弃和数据库及附属文件的峰值占用。比较结果时保持同一主机和背景负载。

## 原生安装、升级和回退

手动运行 **Build Debian native package** 并勾选 `lifecycle`，或用发布标签触发同一流程。Debian 12、13 各运行两套隔离的 systemd-nspawn 环境。第一套验证候选包 `1.0.0` 的全新安装和重启。第二套先安装已发布基线，再升级到该候选包，修改数据标记、重启并回退。每步核对完整版本号、核心健康、DNS 协议应答、数据标记、监听地址、端口、规则更新开关及事务清理。重启应保留新标记，回退应恢复原标记。四次验证使用同一份原生包。只有标签流程能在验证通过后将该包附到草稿。手动运行不发版。

在线基线版本及归档 SHA-256 由 `scripts/baselines.json` 固定。`scripts/prepare-baseline.py` 调用正式更新器的版本比较逻辑，拒绝同版本、降级和不合法的版本。切换基线前必须先发布对应版本，并确保下一次候选版本严格更高。

离线跨版验证可在构建机用下列命令分别准备两个旧版，归档放在自己控制的备份目录。将各输出目录分别作为独立来宾的 `/test/previous`，把本次核验过的包与校验文件放在 `/test/candidate`，将安装器和测试脚本按工作流复制到 `/test`，在全新的隔离来宾内运行 `python3 /test/test-native-lifecycle.py upgrade`。宿主机不能直接执行来宾安装脚本。

```sh
python3 scripts/prepare-baseline.py --version 0.2.8 --archive "$BACKUP/v0.2.8/lovestdns-native-debian-amd64.tar.gz" --output .build/previous-028
python3 scripts/prepare-baseline.py --version 0.3.4 --archive "$BACKUP/v0.3.4/lovestdns-native-debian-amd64.tar.gz" --output .build/previous-034
```

## 原生故障恢复

以下用例在临时目录中运行，模拟磁盘余量、服务控制与健康探测。升降级环境关闭自动规则更新（`UPDATE=no`），规则中断由独立用例覆盖。

```sh
python -m pytest scripts/tests/test_native_rollback.py -k upgrade_low_space -q
python -m pytest scripts/tests/test_native_rule_updates.py -k "interrupted_multi_asset or recovery_at_boot or online_recovery" -q
```

- **空间不足**。停服前检查失败时不得停服。停服后复检失败时应重新启动旧版并执行健康检查。两种情况都核对数据、配置、回退点和事务清理。
- **规则中断**。用合成规则模拟多文件部分替换和重载中断，核对启动恢复后的整套持久文件。在线恢复探测失败须保留备份与待恢复记录，下次更新先恢复再下载。

两套 Debian 用户空间共享宿主机内核。实际 DNS 中断时长、主机重启与断电、启动失败后的日志及人工恢复、长稳运行仍需在隔离主机上另行验证。

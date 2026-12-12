# 验证范围

公开仓库保留可复现的测试程序、构建检查和 API 合成样例。真实主机的验收报告、实例标识、数据统计及迁移备份不作为公开源码发布。

本项目包含 Debian 原生安装/升级/回退、隔离容器验收、DNS 协议查询、配置历史及条件写入、缓存保留与故障回退测试。执行方式见[开发说明](../integrated/README.md)，安装和兼容性要求见[原生部署说明](lovestdns-native-deployment.md)。一次部署的成功不代替其他架构、网络、旧数据版本和长期负载验证。

API 样例使用人工构造的数据和公开保留地址，经真实处理函数产生，来源与校验方式见 [v1 契约](contracts/v1/README.md)。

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

手动运行 GitHub Actions 的 **Build Debian native package** 时可勾选 `lifecycle`。该选项为本次构建设置独立的 `0.2.8-test.<run_id>` 版本和测试产物名称，在 Debian 12、13 两个隔离的 systemd-nspawn 环境中安装已发布的 v0.2.7，升级测试包，重启服务，再回退。每次切换检查版本、DNS 健康、数据标记和事务清理。测试包仅用于验收，不发布到 Release。

此流程默认关闭。它覆盖相同内核上的两套 Debian 用户空间，物理断电、主机重启及长时间运行仍需单独验证。

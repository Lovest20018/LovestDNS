# 独立 DNS 组件构建

独立组件来源与摘要锁定在 `packaging/components.lock.json`。构建阶段使用 Docker 保证环境隔离；Debian 原生部署运行时不依赖 Docker。

## 构建与兼容性验收

```sh
python3 scripts/build-components.py --output .build/components-bundle
python3 scripts/prepare-baseline.py --components-only --output .build/previous
base=.build/previous/lovestdns-native-debian-amd64.tar.gz
python3 scripts/extract-component-baseline.py --package "$base" --sha256 "$(cut -d' ' -f1 "$base.sha256")" --output .build/core-baseline
python3 scripts/test-cache-compatibility.py \
  --baseline-home .build/core-baseline --bundle .build/components-bundle \
  --work .build/cache-compatibility
python3 scripts/test-dnscrypt-compatibility.py \
  --baseline-home .build/core-baseline --bundle .build/components-bundle \
  --work .build/dnscrypt-compatibility
```

- 组件比较使用 `scripts/baselines.json` 锁定的 v1.0.0 正式包。同版本仅用于兼容性对比，跨版升级另见[验证范围](../../docs/verification.md)。
- 输出目录必须为全新目录，已缓存源码下载均会重新核对 SHA-256。
- 构建固定 amd64 架构、基础镜像 digest 与主要编译/运行依赖，并输出组件清单与逐文件摘要：Redis 保持 libc 分配器，Unbound 随 OpenSSL / libevent / hiredis / musl 隔离打包，DNSCrypt 使用校验后的官方发行包，定制 MosDNS 与其过滤扩展单独构建校验。
- 原生打包通过 `--components-bundle .build/components-bundle` 引入组件包，也可用提取器的 `--bundle` 选项从当前锁定组件包建立同版本测试基线。
- 生成的 DNSCrypt 运行配置默认显式关闭 `pqdnscrypt`，未指定 `lb_strategy` 时显式沿用 `p2`（若用户在模板中已显式配置则保留用户选择）。

## 可复现性能基准工具

`scripts/benchmark-dns.py` 与 `scripts/benchmark-dnscrypt.py` 提供基于独立回环环境与受控本地上游的压测对照，使用 `dnsperf`（支持 `-v` 逐请求延迟）记录 P50/P95/P99、答案一致性校验与进程资源采样，不修改运行中实例的数据：

```sh
# Redis / Unbound / MosDNS 对照基准（需 Linux CAP_NET_RAW 用于旁路答案校验）
sudo python3 scripts/benchmark-dns.py \
  --baseline-home .build/core-baseline --bundle .build/components-bundle \
  --dnsperf /usr/bin/dnsperf --work .build/performance \
  --duration 120 --repeats 5 --qps 1000 \
  --cases baseline,redis-only,unbound-only,combined,combined-20ms \
  --scenarios hot,mixed90
python3 scripts/report-dns-benchmark.py .build/performance/results.json \
  --output .build/performance/report.json

# Redis 超时边界测试
python3 scripts/test-cachedb-timeout.py \
  --baseline-home .build/core-baseline --bundle .build/components-bundle \
  --work .build/redis-stall

# DNSCrypt 加密转发基准（需独立 network namespace）
python3 scripts/benchmark-dnscrypt.py \
  --baseline-home .build/core-baseline --bundle .build/components-bundle \
  --dnsperf /usr/bin/dnsperf --work .build/dnscrypt-comparison \
  --duration 120 --repeats 5 --qps 100
```

- 可选 `--cpu-layout controller=0,fixture=1,redis=2,unbound=3,capture=4,generator=5+6` 为各角色分配不重叠的 CPU 亲和性集合；`--entry mosdns` 可测量经由 MosDNS 入口的热缓存路径。
- 压测报告要求发送量偏差在 ±1% 内、有效 QPS 达标 98% 以上且旁路抓包答案逐条匹配；具体参数说明见各脚本 `--help`。

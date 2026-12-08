# 独立组件补丁候选

本目录中的源码补丁不参与默认组件构建或官方默认打包流程。`packaging/components.lock.json` 默认指向官方 DNSCrypt 二进制；可选的 DNSCrypt 源码构建由 `packaging/dnscrypt-source.lock.json` 单独锁定。

## 源码候选构建与功能测试

显式构建 DNSCrypt 源码候选（支持 `upstream`、`buffer`、`udp`、`cache`、`combined` 变体）：

```sh
python3 scripts/build-dnscrypt-source.py \
  --source-archive /path/to/dnscrypt-2.1.20.tar.gz \
  --toolchain-archive /path/to/go1.27.3.linux-amd64.tar.gz \
  --variants upstream,combined \
  --work /new/disposable/candidates
```

- `combined` 依次应用接收队列、UDP 报文分配与缓存分片三项补丁；所有产物附带 `source-manifest.json`，标记 `candidate_only=true`。
- 需将已核验的 `combined` 变体打入原生试用包时，可在 `scripts/build-native-package.py` 中显式传入 `--dnscrypt-source-candidate /path/to/normal/combined`（或在 `native-package.yml` 手动触发时勾选 `reviewed_dnscrypt`）。

在启用回环接口的独立 Linux network namespace 中运行功能与权限验证：

```sh
# 受控功能回归（HTTP/1.1 & HTTP/2、直连/SOCKS、短 TTL 与 MosDNS 分流）
unshare --net sh -c 'ip link set lo up && exec python3 scripts/test-dnscrypt-source-function.py \
  --candidates /inputs/normal --baseline-home /opt/lovestdns-validation/current \
  --work /tmp/source-function --cases upstream,combined'

# UDP 权限与接收队列契约校验（覆盖有/无 CAP_NET_ADMIN 与 IPv4/IPv6）
unshare --net sh -c 'ip link set lo up && exec python3 scripts/test-dnscrypt-udp-runtime.py \
  --baseline-home /opt/lovestdns-validation/current \
  --candidates /inputs/normal --cache-candidate /inputs/cache \
  --work /tmp/udp-runtime'
```

## 隔离原生与容器试验入口

- **原生整包隔离试验**：使用 `scripts/build-dnscrypt-native-trial.py` 从已核验基础归档生成匹配的 `control` / `combined` 两包，再用 `scripts/test-dnscrypt-native-trial.py` 在独立 `ip netns` 内对全新 `dnstrial-*` 测试实例验证安装、升级、RDB 复用、回退与故障恢复。
- **容器隔离试验**：使用 `scripts/build-dnscrypt-container-trial.py` 生成离线对照镜像，结合 `scripts/test-integrated-container.py --offline` 与隔离 DoH 夹具容器验证 `control ↔ combined` 切换。
- **定速基准对照**：`scripts/benchmark-dnscrypt-source.py --help` 提供带单调时钟发送器的离线基准入口（不修改宿主机全局 sysctl）。

## 补丁说明与单元测试

- **`dnscrypt-2.1.20-udp-receive-buffer.patch`**：将 Linux 监听端 `SO_RCVBUFFORCE=4096` 改为 `SO_RCVBUF=256*1024`，受 `net.core.rmem_max` 约束，不修改全局 sysctl 且不依赖 `CAP_NET_ADMIN`。回归测试见 `packaging/components/tests/dnscrypt_udp_buffer_test.go`。
- **`dnscrypt-2.1.20-udp-packet-allocation.patch`**：将约 4 KiB 接收缓冲区移出监听循环，收到请求后复制实际报文字节再交由同步/异步路径处理，保持最大 4095 字节上限且避免异步缓冲区别名。所有权回归测试见 `packaging/components/tests/dnscrypt_udp_ownership_test.go`。
- **`dnscrypt-2.1.20-cache-sharding.patch`**：对本地响应缓存分片以降低并发锁竞争（仅在 `cache` / `combined` 变体中启用）。

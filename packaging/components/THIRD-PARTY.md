# LovestDNS 组件来源与随包声明

本包对应的应用提交见 `dist/build-manifest.json` 中的 `source_commit`。可从 [LovestDNS 源码仓库](https://github.com/Lovest20018/LovestDNS) 检出该提交，参阅 `integrated/README.md` 和 `packaging/components/README.md` 获取构建步骤。项目采用 GNU GPLv3，保留 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS) 的上游归属。

- MosDNS 基于 [kkkgo/mosdns](https://github.com/kkkgo/mosdns)，上游源码、提交与摘要由 `mosdns-filter.lock.json` 确定，许可证见 `LICENSE`。本项目的变更位于对应源码中的 `packaging/components/mosdns_filter.py` 和 `packaging/components/mosdns-filter/`。
- Redis、Unbound、DNSCrypt-proxy 的来源见 `components.lock.json`，许可声明分别位于 `components/redis/licenses/`、`components/unbound/licenses/`、`components/dnscrypt/licenses/`。Redis 7.2 系列采用 BSD-3-Clause。
- musl、OpenSSL、libevent、hiredis 和 Expat 的许可文本存放在 runtime-licenses/。runtime-licenses.json 记录上游来源、摘要及允许的库文件名，runtime-inventory.json 逐项列出实际动态库与对应许可。全量构建还提供 component-build-info.json，记录 Alpine 构建环境和软件包清单。
- 前端依赖声明见 `dist/THIRD-PARTY.txt`。Python 依赖的版本与摘要见 `requirements.lock.txt`，各 wheel 保留原始元数据和上游随附的许可证。
- 规则文件的来源及摘要见 `rules-seed.lock.json`。其他项目的商标及版权归各自权利人所有。

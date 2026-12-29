# 来源设备导入、自动观测与可选的 RouterOS 配置

适用于 v1.1.0-rc.1 起的原生 Linux 实例。查询日志只能直接得到 DNS 入口看到的源地址。网关代查、NAT 或代理可能使多台设备共用一个来源，无法从这一条地址还原所有终端。

## 导入和批量编辑（v1.1.0-rc.2）

在 **系统设置 → 来源设备 → 已备注设备** 选择 **导入 / 批量编辑**。准备 IP、MAC、备注三列，可以直接从表格复制，也可使用 UTF-8 CSV 文件。支持下载模板。无需修改主路由、开启查询采集或设置 PTR。文件只发送到当前管理实例处理，请妥善保管导出文件。

```csv
IP,MAC,备注
192.168.1.8,02:11:22:33:44:55,书房打印机
192.168.1.2,,电视
```

1. 一次最多 1000 行，文件不超过 256 KiB。无表头时按示例顺序填写。IP 必填，支持 IPv4 和 IPv6。MAC 可留空，接受冒号、短横线或连续 12 位十六进制。新设备需要备注，最长 64 个字符。
2. 先 **预览导入**，检查新增、补充 MAC、改名、跳过和冲突。按 IP 匹配，默认保留原备注。同名设备按地址独立处理。重复 IP、重复 MAC、与其他设备档案或已确认 MAC 冲突的行会跳过。修正输入后重新预览。确认前不会写入档案，预览后目录变化需要重新预览。
3. 批量改名时，先导出 CSV，修改备注后勾选 **覆盖已有备注** 再预览。空白备注不会清除原名称。多地址设备请在管理面板单独改名。导出按已绑定 IP 每地址一行，优先使用档案 MAC，仅单 IP 且只有一项已确认 MAC 时可用确认值补全。CSV 不含设备分组、未绑定设备、观测历史和接口确认关系，完整恢复请使用实例备份。
4. 档案 MAC 供搜索和核对，独立于实时观测和接口上的人工确认。管理面板可以移除档案 MAC。解绑或转移 IP 会一起移除该地址的档案 MAC。发现不同 MAC 或相同 MAC 出现在其他地址时，先核对双栈、私有地址或租约复用，再决定是否修改。不会自动迁移备注。

## 只关闭 PTR，保留本地 MAC

在 **系统设置 → 来源设备 → 识别设置 → 自动观测与名称建议** 中展开 **高级选项 · PTR 名称建议**，清空局域网 PTR 服务器，勾选 **保存自动观测** 并点击 **保存观测设置**。rc.1 可直接在来源设备中展开 **自动观测与名称建议**。此操作不会更改 RouterOS 的 DHCP 设置或手工备注。若无需本地 MAC 观测，也可以取消勾选。

## 启用与核对

1. 在 **查询记录** 开启采集。初始状态下不自动保存设备观测，也不向路由器发出反查。
2. 在 **系统设置 → 来源设备 → 识别设置 → MAC 关联建议** 选择终端直连的受信任 LAN 接口并保存。已有 MAC 关联建议用户也需要单独开启自动观测。
3. 在同页的 **自动观测与名称建议** 中勾选 **保存自动观测**。只需要 MAC 时保留空白服务器。名称建议属于高级选项，可不选 MAC 接口，填写提供本地记录的私网 DNS 地址和 UDP 端口，默认 53。升级保留现有设置。若之前已配置反查，可清空服务器后保存以停止请求并清除缓存名称。
4. 保存后让终端直接发起几次 DNS 查询，等待一至两轮采样，在 **识别设置** 中点 **刷新观测**，再到 **待备注来源** 点 **刷新来源**。检查观测详情、查询日志与实际终端是否一致。
5. 对尚未备注的 IP，可点 **采用** 将 PTR 名称的首段作为备注。已有同名设备时先核对是否应关联，系统不会自动合并。已备注设备请通过 **管理 → 编辑备注** 主动修改。

### 证据和保留期

- 每 30 秒在后台处理最近 120 秒有查询的来源，最多跟踪 512 个来源。仅直连、接口无歧义且近期已确认的可达邻居用于自动记录。网关、共用 MAC、查询早于邻居更新、陈旧或静态条目均不能作为自动 MAC 证据。
- 低频设备发出查询后 10 秒内邻居才变为可达时，可短暂显示候选 MAC。候选无法直接确认或关联，需在邻居更新后再次查询。可选的 PTR 刷新不会延长旧 MAC 的证据有效期。
- MAC 在同一接口作用域内变化，先提示待确认。不同轮次再次看到新 MAC 且有更新的查询，才记录一次变化。断开重连、隐私地址、租约复用都可能造成变化。请核对后再确认 MAC 或调整地址绑定。观测仅作线索，历史统计仍沿用现有人工地址分组。
- 本地管理地址不推断厂商，全球管理地址按离线前缀提示注册组织，可能对应网卡厂商。精简表来自 [IEEE MA-L 公开登记](https://regauth.standards.ieee.org/standards-ra-web/pub/view.html)，覆盖部分常见品牌。维护者可下载 [oui.csv](https://standards-oui.ieee.org/oui/oui.csv) 后运行 `python scripts/build-source-oui.py oui.csv` 更新。运行时不外传 MAC。
- 反查只处理 RFC 1918 与 IPv6 ULA 私网来源，使用指定的私网 DNS，拒绝本机目标。不使用系统解析器，不回退公网。每轮最多 8 次，单次 1 秒。成功缓存按 TTL，最长 30 分钟，失败退避 5 分钟。路由器能看到被反查的 IP。
- 观测和设置保存在实例状态目录的 `source-observations.sqlite`。最多 512 个地址，每个地址最近 10 条变化，超过 30 天不活跃的地址和过期变化会清理。关闭查询采集暂停更新，关闭自动观测还会隐藏结果。**清空查询记录** 同时清除活动实例的观测数据，保留手工备注和绑定。已有主机备份仍可能包含历史记录。

## RouterOS

以下步骤仅供需要自动主机名建议的用户参考。上游路由器可能将未命中的私网反查转发给外部服务器。若默认 NXDOMAIN 规则覆盖局域网名称或私网反向域，建议保留拦截，使用上面的离线导入功能。无需为设备备注放宽整个反向域的规则。

下例以主路由 `192.168.1.1` 和终端 `192.168.1.8` 为例，请换成本地地址。反查指向 DHCP 所在的主路由，Fake-IP 网关和客户端的正常 DNS 入口不需要调整。

### 优先使用内置功能

1. 在 RouterOS 的 **IP → DHCP Server** 查看对应服务器是否提供 `add-dns-entries`。先记录原值、后缀、网络的 domain 和现有 lease-script。若已通过脚本维护同名记录，请勿重复启用。配置前确认下发域名的影响，网络未设置 domain 时，此选项也可能下发后缀。
2. 支持时为目标 DHCP 服务器启用自动注册。下例中的 `dhcp-lan` 是示例名。没有该选项时参阅后面的脚本。

   ```routeros
   /ip dhcp-server set [find where name="dhcp-lan"] add-dns-entries=yes add-dns-entries-suffix=lan
   ```

3. 让一台有唯一主机名的终端重新获取租约，在 **IP → DNS → Static** 核对动态记录。无主机名、重复主机名和未续租的设备可能暂时没有记录。详见 [RouterOS DHCP Server](https://manual.mikrotik.com/docs/network-management/dhcp/server/)。
4. 确保 LovestDNS 主机能访问路由器 DNS。RouterOS 的 `allow-remote-requests` 会影响所有地址，在开启前先用输入防火墙仅允许受信任主机访问 DNS，阻止 WAN 访问。检查反向区域未被转发回 LovestDNS。参考 [RouterOS DNS](https://manual.mikrotik.com/docs/network-management/dns/)。
5. 从 LovestDNS 主机验证与功能相同的非递归反查，替换为实际有租约的地址。

   ```sh
   dig @192.168.1.1 -p 53 -x 192.168.1.8 +norecurse +time=1 +tries=1
   ```

   预期 ANSWER 中只有一个对应此地址的 PTR，例如 `tv.lan.`。若只有正向 A 记录、响应为空或 REFUSED，先核对 DNS 静态表、租约与访问策略。确认后再在 LovestDNS 保存服务器地址。测试结果取决于 RouterOS 版本及实际租约。

### 旧版本的可选 lease-script

下面是针对单个 IPv4 DHCP 服务器的示例，未在所有 RouterOS 版本实测。先导出已有配置并在测试租约验证。脚本应放在目标 DHCP 服务器的 **Lease Script** 中。若原有脚本已执行其他业务，请合并处理逻辑并保留原脚本。不要同时启用内置注册。变量说明见 [RouterOS 脚本手册](https://manual.mikrotik.com/docs/developer-guides/scripting/) 和 [租约变量讨论](https://forum.mikrotik.com/t/dhcp-server-script-internal-global-variables/148563)。

```routeros
:local addr $leaseActIP
:local tag ("lovestdns-lan-" . $leaseActMAC)
:local host $"lease-hostname"
:if ($leaseBound = 1) do={
    :foreach id in=[/ip dns static find where comment=$tag] do={
        /ip dns static remove $id
    }
    :if (([:len $host] > 0) && ([:len $host] <= 63) && ($host ~ "^[a-zA-Z0-9][a-zA-Z0-9-]*\$")) do={
        :local fqdn ($host . ".lan")
        :if (([:len [/ip dns static find where name=$fqdn]] = 0) && ([:len [/ip dns static find where address=$addr]] = 0)) do={
            /ip dns static add name=$fqdn address=$addr ttl=5m comment=$tag
        }
    }
} else={
    :foreach id in=[/ip dns static find where comment=$tag and address=$addr] do={
        /ip dns static remove $id
    }
}
```

脚本仅维护专属标记的条目，避免使用该前缀标记手工配置。多台 DHCP 服务器需使用不同的标记前缀。若释放事件丢失，静态条目不会因 TTL 到期自动删除，需要人工对照有效租约清理。依次验证绑定、换 IP、释放和同名冲突，再按上面的命令检查 PTR。停用时恢复原脚本或内置选项，核对后只清理本脚本创建的条目，并恢复原有 DNS 访问策略。LovestDNS 侧清空服务器地址即可停止反查。

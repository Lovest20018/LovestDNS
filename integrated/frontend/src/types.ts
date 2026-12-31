export interface EnvVar {
  key: string;
  label: string;
  description: string;
  defaultValue: string;
  type: 'select' | 'text' | 'number' | 'ip_port';
  options?: { value: string; label: string }[];
  requiresCNAUTO?: boolean;
  group: 'basic' | 'cn_routing' | 'ipv6' | 'advanced' | 'custom_forward' | 'debug';
  placeholder?: string;
  min?: number;
  max?: number;
}

export const ENV_VARS: EnvVar[] = [
  // basic
  {
    key: 'CNAUTO',
    label: '大陆智能分流',
    description: '是否开启大陆智能分流，位于境外可配置为 no。关闭后除递归以外的功能将不会工作。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启' },
      { value: 'no', label: '关闭' },
    ],
    group: 'basic',
  },
  {
    key: 'DNSPORT',
    label: 'DNS 端口',
    description: '设置 DNS 服务器端口，仅在 CNAUTO=no 时生效。',
    defaultValue: '53',
    type: 'number',
    min: 1,
    max: 65535,
    group: 'basic',
  },
  {
    key: 'DNS_SERVERNAME',
    label: '服务器名称',
    description: 'DNS 服务器名称，Windows nslookup 时会显示。不含空格的英文字符串。',
    defaultValue: 'LovestDNS',
    type: 'text',
    group: 'basic',
  },
  {
    key: 'TZ',
    label: '时区',
    description: '系统运行时区，仅影响日志输出，不影响程序运行。',
    defaultValue: 'Asia/Shanghai',
    type: 'text',
    placeholder: 'Asia/Shanghai',
    group: 'basic',
  },
  {
    key: 'UPDATE',
    label: '数据更新频率',
    description: '检查更新根域数据和 IP 地理位置数据（GEOIP）的频率。daily=每天凌晨2点，weekly=每周6凌晨3点，monthly=每月1号凌晨5点。',
    defaultValue: 'weekly',
    type: 'select',
    options: [
      { value: 'no', label: '不更新' },
      { value: 'daily', label: '每天' },
      { value: 'weekly', label: '每周' },
      { value: 'monthly', label: '每月' },
    ],
    group: 'basic',
  },
  {
    key: 'SERVER_IP',
    label: '服务器外部 IP',
    description: '向客户端公布的 DNS 服务器地址，并用于 lovest.dns 记录（兼容 paopao.dns）。不会更改主机监听地址。',
    defaultValue: '',
    type: 'text',
    placeholder: '10.10.10.8',
    group: 'basic',
  },
  // cn_routing
  {
    key: 'SOCKS5',
    label: 'SOCKS5 代理',
    description: '为分流非 CN 域名优先使用 SOCKS5 查询。加 @ 前缀强制走 socks5，如 @10.10.10.8:7890。初始化约需3分钟延迟测试。',
    defaultValue: '',
    type: 'text',
    placeholder: '10.10.10.8:7890 或 @10.10.10.8:7890',
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  {
    key: 'CNFALL',
    label: '递归回退转发',
    description: '递归查询网络质量差时是否回退到转发查询。yes=兼顾质量和网络，no=保证实时准确但要求网络稳定。推荐公网IP一级路由下设为 no。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启回退' },
      { value: 'no', label: '仅递归' },
    ],
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  {
    key: 'STALE_WAIT_MS',
    label: '过期缓存应答等待',
    description: 'Unbound 有可用过期缓存时，等待新结果的时间（同时作为递归与转发实例的默认回退值）。缩短可减少部分慢查询，也可能更频繁返回旧地址。',
    defaultValue: '1800',
    type: 'select',
    options: [
      { value: '1800', label: '默认 1800 毫秒' },
      { value: '1000', label: '1000 毫秒' },
      { value: '500', label: '500 毫秒' },
    ],
    group: 'cn_routing',
  },
  {
    key: 'RAW_STALE_WAIT_MS',
    label: '本地递归过期等待（独立覆盖）',
    description: '仅覆盖本地递归实例（unbound-raw）的过期缓存等待时间；关闭“覆盖”则沿用 STALE_WAIT_MS。不影响境外转发实例。',
    defaultValue: '1800',
    type: 'select',
    options: [
      { value: '1800', label: '1800 毫秒' },
      { value: '1000', label: '1000 毫秒' },
      { value: '500', label: '500 毫秒' },
    ],
    group: 'cn_routing',
  },
  {
    key: 'FORWARD_STALE_WAIT_MS',
    label: '境外转发过期等待（独立覆盖）',
    description: '仅覆盖境外转发缓存实例（unbound-forward）的过期缓存等待时间；关闭“覆盖”则沿用 STALE_WAIT_MS。',
    defaultValue: '1800',
    type: 'select',
    options: [
      { value: '1800', label: '1800 毫秒' },
      { value: '1000', label: '1000 毫秒' },
      { value: '500', label: '500 毫秒' },
    ],
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  {
    key: 'RAW_STALE_MAX_AGE',
    label: '本地递归过期缓存最大有效期（秒）',
    description: '限制本地递归实例（unbound-raw）允许复用 Redis / 内存过期缓存的最大时长，默认 86400 秒（24 小时）；仅允许 0（不限制）或 60–604800 秒。',
    defaultValue: '86400',
    type: 'number',
    min: 0,
    max: 604800,
    group: 'cn_routing',
  },
  {
    key: 'EXPIRED_FLUSH',
    label: '过期缓存清理',
    description: '监测乐观缓存，递归失败后主动回收清除过期记录，提高解析实时性。需 CNAUTO 和 CNFALL 均为 yes。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启' },
      { value: 'no', label: '关闭' },
    ],
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  {
    key: 'USE_MARK_DATA',
    label: '全球域名标记库',
    description: '自动下载预先标记的全球百万域名库，优化 DNS 泄漏问题，提供更快速精准的分流，但占用更多内存。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启' },
      { value: 'no', label: '关闭' },
    ],
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  {
    key: 'CN_TRACKER',
    label: 'BT Tracker 强制加密',
    description: '强制 tracker 域名走 dnscrypt 解析，可避免 fakeip 连接 tracker。自动下载最新 tracker 列表。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启' },
      { value: 'no', label: '关闭' },
    ],
    requiresCNAUTO: true,
    group: 'cn_routing',
  },
  // ipv6
  {
    key: 'IPV6',
    label: 'IPv6 模式',
    description: '开启后，中国大陆以外的双栈域名仅返回 IPv4 地址。纯 IPv6 域名指只有 IPv6 地址的域名。选择原始记录可保留原始应答。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭 IPv6' },
      { value: 'yes', label: '开启 IPv6' },
      { value: 'only6', label: '仅对纯 IPv6 域名返回 IPv6 地址' },
      { value: 'yes_only6', label: '大陆启用，其他地区仅限纯 IPv6 域名' },
      { value: 'raw', label: '原始记录（不做处理）' },
    ],
    requiresCNAUTO: true,
    group: 'ipv6',
  },
  // custom_forward
  {
    key: 'CUSTOM_FORWARD',
    label: '自定义转发 DNS',
    description: '将 force_forward_list.txt 内的域名转发到指定 DNS 服务器。可配合第三方旁网关 fakeip、域名嗅探等特性。',
    defaultValue: '',
    type: 'ip_port',
    placeholder: '10.10.10.3:53',
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  {
    key: 'CUSTOM_FORWARD_TTL',
    label: '转发缓存时间下限（TTL）',
    description: '设置 CUSTOM_FORWARD 的 TTL 最小值，0 表示不限制。',
    defaultValue: '0',
    type: 'number',
    min: 0,
    max: 604800,
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  {
    key: 'AUTO_FORWARD',
    label: '自动转发大陆以外的查询',
    description: '配合 CUSTOM_FORWARD 使用，非 CN 大陆 IP 域名直接转发到 CUSTOM_FORWARD。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
    ],
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  {
    key: 'AUTO_FORWARD_CHECK',
    label: '自动转发前检查',
    description: 'AUTO_FORWARD=yes 时，转发前是否检查域名有效性，避免产生无效查询。',
    defaultValue: 'yes',
    type: 'select',
    options: [
      { value: 'yes', label: '开启检查' },
      { value: 'no', label: '不检查' },
    ],
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  {
    key: 'AUTO_CHECK_TIMEOUT_MS',
    label: '自动检查超时后转发',
    description: '仅在自动转发和转发前检查均开启时生效。超时会把尚未确认有效的 A / AAAA 查询发给自定义 DNS，可能增加外发查询。',
    defaultValue: '0',
    type: 'select',
    options: [
      { value: '0', label: '保持原有等待' },
      { value: '500', label: '500 毫秒' },
      { value: '300', label: '300 毫秒' },
    ],
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  {
    key: 'RULES_TTL',
    label: 'TTL 规则有效期',
    description: '值大于0时生效，将 force_ttl_rules.txt 中指定域名转发到指定 DNS 并修改 TTL。',
    defaultValue: '0',
    type: 'number',
    min: 0,
    max: 604800,
    requiresCNAUTO: true,
    group: 'custom_forward',
  },
  // advanced
  {
    key: 'USE_HOSTS',
    label: '读取 Hosts 文件',
    description: '启动时读取主机 /etc/hosts。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
    ],
    requiresCNAUTO: true,
    group: 'advanced',
  },
  {
    key: 'HTTP_FILE',
    label: 'HTTP 文件服务',
    description: '开启 7889 端口的 HTTP 静态文件服务器映射 /data 目录，可与其他服务共享文件。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
    ],
    group: 'advanced',
  },
  {
    key: 'SHUFFLE',
    label: '打乱解析结果顺序',
    description: '随机调整记录顺序以分散负载。精简模式仅返回匹配类型的记录，截断模式最多随机返回 3 条。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
      { value: 'lite', label: '精简模式 (lite)' },
      { value: 'trnc', label: '截断模式 (trnc)' },
    ],
    requiresCNAUTO: true,
    group: 'advanced',
  },
  {
    key: 'ADDINFO',
    label: '附加诊断信息',
    description: '在 DNS 应答的附加区中增加调试信息（来源、延迟、失败原因），用 dig 可追踪。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
    ],
    requiresCNAUTO: true,
    group: 'advanced',
  },
  // debug
  {
    key: 'SAFEMODE',
    label: '安全模式',
    description: '仅作调试使用，内存环境异常无法正常启动时尝试启用。',
    defaultValue: 'no',
    type: 'select',
    options: [
      { value: 'no', label: '关闭' },
      { value: 'yes', label: '开启' },
    ],
    group: 'debug',
  },
  {
    key: 'QUERY_TIME',
    label: '转发最大时间',
    description: '限制 DNS 转发最大时间，随意更改可能导致查不到结果。仅作调试使用。',
    defaultValue: '2000ms',
    type: 'text',
    placeholder: '2000ms',
    group: 'debug',
  },
];

export const GROUP_LABELS: Record<string, { label: string; icon: string }> = {
  basic: { label: '基础配置', icon: 'Settings' },
  cn_routing: { label: '大陆分流', icon: 'GitBranch' },
  ipv6: { label: 'IPv6', icon: 'Globe' },
  custom_forward: { label: '自定义转发', icon: 'ArrowRightLeft' },
  advanced: { label: '高级选项', icon: 'Sliders' },
  debug: { label: '调试', icon: 'Bug' },
};

export const LIST_FILE_INFO = [
  {
    key: 'force_forward_list',
    filename: 'force_forward_list.txt',
    title: '强制转发域名列表',
    description: '强制转发到 CUSTOM_FORWARD DNS 服务器的域名列表。需配置 CUSTOM_FORWARD 才生效。',
    requiresForward: true,
    defaultContent: `# 强制转发域名列表
# 语法: domain: | full: | regexp: | keyword: 开头
# domain: 匹配域名及子域名
# full: 精确匹配
# regexp: 正则匹配
# keyword: 关键字匹配
# 省略前缀默认为 domain:

domain:bing.com
domain:googleapis.cn
domain:xn--ngstr-lra8j.com
domain:gvt1.com
domain:android.googleapis.com
domain:play.googleapis.com`,
  },
  {
    key: 'force_dnscrypt_list',
    filename: 'force_dnscrypt_list.txt',
    title: '强制 DNSCrypt 域名列表',
    description: '强制使用 DNSCrypt 加密查询的域名列表。适合境外域名获取原始记录。',
    requiresForward: false,
    defaultContent: `# 强制 DNSCrypt 域名列表

domain:ip.03k.org
domain:msftncsi.com
domain:msftconnecttest.com
domain:time.windows.com
domain:ntp.msn.com
domain:time-ios.apple.com
domain:time.apple.com
domain:pool.ntp.org
domain:xbox.ipv6.microsoft.com
domain:xncsi.xboxlive.com
domain:x1ds.xboxlive.com`,
  },
  {
    key: 'force_recurse_list',
    filename: 'force_recurse_list.txt',
    title: '强制递归域名列表',
    description: '强制使用本地递归查询的域名列表。一般不建议使用，强制递归的域名不受 CNFALL 回退保护。',
    requiresForward: false,
    defaultContent: `# 强制递归域名列表
# 注意: 大部分场景不适用于此列表

domain:whoami.ds.akahelp.net
domain:whoami.03k.org
domain:nstool.netease.com
domain:ntp.aliyun.com
domain:time.edu.cn
domain:ntp.org.cn
domain:localhost.ptlogin2.qq.com
domain:localhost.sec.qq.com`,
  },
];

export interface CustomModZone {
  zone: string;
  dns: string;
  ttl: number;
  seq: 'top' | 'top6' | 'list';
  socks5: 'yes' | 'no';
}

export interface CustomModSwap {
  env_key: string;
  cidr_file: string;
}

export interface CustomModHost {
  env_key: string;
  zone: string;
}

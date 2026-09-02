# Top10研究入口：首批离线基础

> 历史阶段说明，以下限制描述首批合成实现，不再代表当前能力。当前真实输入、数据补采、因子、受控模型宿主及剩余阻塞见[真实数据验收入口](a-share-top10-real-acceptance.md)。保留本页用于复查早期缺陷，不能把旧52项测试当成完整投研完成。

状态：`OFFLINE_UNRELEASED`。这是批准fork内的实现，不是新ASV3代理；**尚不能运行真实完整投研，也不能发布真实Top10或收益。**

入口：[a_share_top10_research.py](../tools/a_share_top10_research.py)。零第三方依赖，不包含模型客户端、网络采集、因子计算器或调仓器。

## 本批做什么

1. 核对fork URL、上游祖先提交，保存实际提交、入口、四份原生Skill和金融工具指纹。
2. 从实际 `skills/investment-team.md` 提取四个原生研究任务正文。冻结证据、第五个量价角色和跨公司负责人是明确的fork适配，不宣称上游原来已有Top10 API。
3. 为四个原生角色提供相同公共事实，为量价角色增加独立量价视图。只改变量价输入时，四个基础请求的指纹不变。没有导入ASV3、V11、CZSC、旧Ridge、旧Top30名单或圆桌。
4. 原响应到达后先原样保存，再验证。冻结输入/前序断点损坏，也保留到达的原响应。错误阻断负责人完成状态；不覆盖旧响应，不重试，不启用备用模型。
5. 本地重验追加新审计，保留失败记录。校验器版本改变后旧审计须重新验证；不重新调用模型。另一日期/证据包的断点不能冒充本次完成；负责人断点还绑定全部研究报告。
6. 校验明确的事实引用、单位、身份与覆盖集合；不扫描叙述年份或`10-K`来猜财务事实。不按观点乐观程度设门，不改负责人顺序，不强制填满名单。

本批允许的 `data_kind` 只有 `SYNTHETIC_TEST`，模型只允许 `offline-fixture`，公司ID为`SYN_*`，源URL为`https://example.invalid/*`。**这不是降级或临时假研究，而是拒绝真实运行的工程测试开关。** 真实模型身份须由后续宿主验证，不能仅信模型在JSON中自报。

## 输入与时点

完整合成样例在[回归测试的fixture函数](../tests/test_a_share_top10_research.py)。输入要求研究日期、比较范围、最终名额、研究与长期背景窗口、模型、并发、重试及fallback显式保存。比较范围必须大于名额，名额上限10；样例用3家虚拟公司、名额2，不改变产品Top10目标。

三种模式不自动切换。已知发布时间和可用时间不能晚于冻结时点；严格历史模式还检查历史观察时间，当前模式要求实际抓取也先于冻结。重建模式可保留真实较晚观察/抓取时间，但不能把未来公告放回过去。

这里校验的是**输入合同及时间字段**，不是独立证明档案的真实性、历史版本或修订链。后续真实数据接入还须核对源文件与可得性证据。不能因为字符串通过校验就宣称消除了所有未来信息。

`UNKNOWN`不是0；核心未知阻断完整范围完成。非核心未知可明确保留。`NOT_APPLICABLE`必须有理由并保留已有原值；`KNOWN_ZERO`必须确为0。当前应用性理由仍由调用者提供，真实业务适用性判定尚待逐工具接入。

Alpha包绑定先冻结的公共事实指纹；目前其中数值仅是合成样例，**14个真实Alpha特征的算法及输入血缘未验收**。真实采集阶段也不得由量价结果反向改变公共搜证范围。

## 保存与命令

在fork目录执行，Python路径按本机环境配置；所有运行目录必须使用新名称。

```sh
python tools/a_share_top10_research.py prepare --input fixture.json --run-dir local/example-new-run
python tools/a_share_top10_research.py ingest --run-dir local/example-new-run --role business-analyst --response response.txt
python tools/a_share_top10_research.py revalidate --run-dir local/example-new-run --role business-analyst
python tools/a_share_top10_research.py request --run-dir local/example-new-run --role team-lead
python tools/a_share_top10_research.py status --run-dir local/example-new-run
```

`fixture.json`与`response.txt`为调用者明确提供的合成文件，不是可省略的真实数据。完整自动验收可直接运行下面的测试，无需手工编写响应。

| 文件 | 含义 |
|---|---|
| `input.json`、`run.json` | 冻结输入、来源身份与指纹；始终不可发布 |
| `requests.json` | 五份角色请求及各自证据视图、原生任务、结构化输出合同 |
| `leader-request.json` | 前五份有效报告到齐后才生成；不是预选好名单后补理由 |
| `角色.raw` | 原始字节，只能新建不能覆盖；目录权限700，文件600 |
| `角色.audit.时间戳.json` | 解析结果、校验错误、原响应/请求/校验器指纹；每次追加 |

`OFFLINE_COMPLETE`只表示合成响应与本批合同匹配；`publishable=false`、`financial_math_verified=false`始终保留。状态中`provider_calls=0`是因为本入口根本没有提供商调用路径，不是对外部人工操作的费用统计。

原响应可继续导入保存，包括模拟已在途响应；这不代表许可派发新请求。并发≤2、无重试、无fallback的**配置检查已实现，真实调度/SDK执行约束尚未实现**。

## 金融工具的最小修正与边界

原生[financial_rigor.py](../tools/financial_rigor.py)修正：市值零/负数/非有限值不能通过；跨源偏差对负中位数使用绝对分母，零中位数下的非零值视为冲突；有限值/来源数检查；决策计算保留Decimal，命令行输入不先转为float。

没有改变质量筛选阈值、旧缩减器、候选、价格、成本或历史收益。正数市值的原1%提示/5%失败规则不变。跨源函数仍保留既有默认2%参考中位数容差及返回类型，**不能直接把它当作原生“双源差异>1%”已实现**。真实适配须明确源间差异基准、按原合同标记，并验证两源独立性；参考中位数不能替代源值。

这些修正不等于整套金融工具已认证：估值假设锁定、结构化计算清单、报告抽检适配仍待接入。通用`exact_calc`内部仍用浮点表达式求值，不在新运行时的已批准工具白名单中。命令执行成功也不等于数值校验通过，宿主必须读取实际校验结论。

## 验收与下一步

```sh
python -m unittest discover -s tests -p 'test_a_share_top10_research.py'
python -m unittest discover -s tests -p 'test_financial_rigor.py'
python -m unittest discover -s tests -p 'test_report_audit.py'
```

本批分别18、17、17项通过；新增入口及金融工具/两份相关测试文件通过限定范围类型检查。没有运行全量pytest、历史回测或CodeGraph重索引。

生成技能只读检查另发现**既有**`codex-skills/investment-research/SKILL.md`与源生成规则不同步：源文件、生成脚本及该生成文件均与本次开始时的提交一致。本批未修改这个不在入口调用链上的生成物；它不是“所有检查通过”。真实宿主接入前须处理，本入口直接读取原生源Skill，不依赖它。

下一步依次：原生七项筛选/短上市窗口适配 → 财务来源与计算合同 → 锁定Alpha小子集并做数值测试 → 按小范围列数据缺口 → 确认当前研究范围、Flash精确ID和预算后再接真实宿主。初筛仍不能由旧ROE Top30替代，任何真实结果不从本批合成断点复用。

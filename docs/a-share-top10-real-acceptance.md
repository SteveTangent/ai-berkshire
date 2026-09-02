# Berkshire Top10：真实数据与受控宿主验收

日期：2026-08-31。当前状态：`REAL_SOURCE_DEVELOPMENT_NOT_PUBLISHED`。

后续修复以[统一输出与固定财务流程验收](../../../docs/evaluation/2026-08-31-berkshire-flash-30-90/structured-contract-implementation.md)为准：新真实准备默认V3，财务两阶段、其他角色一次报告，首批重要主张本地核对，原回答可零调用重验。本页下文保留早期数据验收和宿主基线，不代表本次真实模型或收益已经通过。

本页接续[首批离线基础](a-share-top10-offline.md)，不新增架构。唯一产品合同是外层仓库的Berkshire Agent Top10 PRD。所有新策略工具位于本fork；没有ASV3、V11、CZSC、旧Top30排序、旧Council或交易接口。

## 原生归属与实际链路

- 上游：`https://github.com/xbtlin/ai-berkshire`，固定祖先`58d09b1c825f3531ae3eace7d1216560511520b2`。
- 已批准fork：`https://github.com/SteveTangent/ai-berkshire`，本批起点`4335610dbb1971846d1ec044632af010d469098e`。
- 未创建本批release提交；运行清单保存实际代码/Skill/输入指纹，不能拿旧提交冒充本批代码已冻结发布。

```text
a_share_research_data（原始账本＋限定新补采）
  ├─ a_share_pit_quality_screen（原生七项／三豁免）
  ├─ financial_rigor + report_audit（原文数值／单位／算术）
  └─ a_share_alpha（固定Qlib来源，原始行情派生14项特征）
       ↓
a_share_top10_acceptance（公共证据先冻结，再附量价视图）
       ↓
a_share_top10_research（读取原生investment-team四角色正文）
       ↓
a_share_flash_host（四角色＋量价角色 → 唯一负责人）
       ↓
原响应先落盘 → 本地校验／追加重验 → 待审核研究名单
```

宿主是对原生Agent Skill执行方式的显式fork适配，不是宣称上游原来就有DeepSeek API或跨公司Top10。研究前搜证与研究时冻结隔离；不允许模型自行访问当前网络补历史。负责人负责研究排序，工具只验事实、合同和完成状态。

## 本次真实验收

配置：[a_share_top10_acceptance.json](../config/a_share_top10_acceptance.json)。固定12家、两个日期；无模型费用。12家是代码顺序的工程范围，不是全A股候选榜，也不是收益样本抽样证明。

| 项目 | 2022-01-10 | 2022-03-28 |
|---|---:|---:|
| 公司数 | 12 | 12 |
| 原生直接通过／豁免待研究 | 11／1 | 11／1 |
| 核心年报数值核对（五字段） | 60／60 | 60／60 |
| 量价特征可计算 | 168／168 | 168／168 |
| 原文业务片段 | 12／12 | 12／12 |
| 进入冻结的业绩预告／快报 | 6 | 11 |
| 被排除的未来公告记录 | 5 | 0 |
| 新模型调用 | 0 | 0 |

五个核对字段是营业收入、归母净利润、经营现金流、基本EPS、加权ROE；同一个财年在两日期重复核对不构成独立样本，去重75项。它不是全部十年财务逐数字双源审计。原始公告和结构化提取是一致性核对，不证明两套独立经济事实。

数据来自现有只读原始账本、Tushare兼容源新补采、巨潮公司公告原文。真实抓取为2026年，模式只能称`HISTORICAL_DISCLOSURE_RECONSTRUCTION`；不假称2022年首次观察。

保留的真实验收包：[final/acceptance.json](../local/top10-real-acceptance-20260831-final/acceptance.json)。`v1`、`v2`、`verified`目录是本次修复中间检查点，保留审计但不作为待发送最新版；没有模型响应或收益需继承。

## 验收命令

在fork目录运行；Python路径按本机环境配置。生成包必须用新的目录名，不覆盖旧包。

```sh
../../.venv/bin/python tools/a_share_top10_acceptance.py \
  --plan config/a_share_top10_acceptance.json \
  --output local/your-new-acceptance-directory
```

限定测试172项与84个子测试通过；9份当前Python工具文件Pyright零错误，使用Node20、实际外层venv；21份生成Skill一致。完整命令、结果和输入hash见外层验收目录的`verification.json`和`acceptance-summary.json`。没有运行整个项目的pytest、历史回放或重建代码索引。

## 已修复的关键问题

1. `exact_calc`改为受限AST＋Decimal；不先用float求值。跨源差异以首个声明源为分母，默认1%，保留轻微差异警示与大差异冲突，不用中位数把差异折半。
2. EPS/BVPS比值不再错误命名为加权ROE；年报EPS不标成TTM。估值基数与研究增长率/目标PE假设分开。
3. 原生报告抽检不会把空结果、全部缺失、单来源明显不符或两来源分歧写成通过；数字检查通过也不授权发布。
4. 原生短上市窗口只缩短到真实上市历史；老公司漏报仍未知。豁免待研究允许进入研究，最终入选需负责人有据确认原条款。
5. 保持此前已批准的利息覆盖输入口径“利润总额＋披露利息”，不因下载到另一个EBIT字段悄悄换公式。原始EBIT另留诊断，不能声称口径天然相同。
6. 最新财务保留报告期；资产负债存量不标成YTD流量。预告利润单位万元，快报利润单位元；预告不是实际利润、摊薄ROE不是加权ROE。
7. Flash只允许精确模型ID和已批准数据hash；预算提前预留，并发至多2、重试0、备用模型0。一次异常锁住本批新请求；已到达原响应先落盘，本地校验修复不再付费。
8. 对照仅复用同日期、同公共证据、同原生请求的四份有效研究。两个负责人独立；增强臂失败不能切对照冒充完成。完整模拟HTTP测试每日期两臂共7次新调用、4份复用；不是实际付费请求。

## 尚未放行，不是代码可伪造的成功

- `news`首次请求达到当前接口日限额；`anns_d`首次请求无权限。失败原始响应/任务已保存，未重试、未换备用源。原始年报和部分预告不能代替全部关键风险公告及新闻搜索。
- 必须解决上述数据访问，或由用户批准明确的公开一手补充路径/较弱诊断范围，再创建新证据版本。不得仅删除`core_blockers`让模型继续。
- [Flash预算草案](../config/a_share_top10_flash_authorization.proposed.json)为`approved=false`，不得当成许可。已提出两个日期各12家的两臂比较，最多42次含工具续轮，费用上限1.10美元。补新证据需重新绑定新输入hash。
- 真实模型输出、最终报告逐项数值审计、Top10及30/60/90/120日同口径收益尚未产生；当前收益字段必须为null，不能用0%或旧实验收益填充。

预计工程不确定性已经降低，但收益是否改善没有证据。解除外部阻塞后先完成一个日期全链验收，第二日期沿用同一规则；不能先查看收益再调整候选或门槛。

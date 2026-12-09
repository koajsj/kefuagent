# 全项目深度审查、开源研究与选择性优化

续修：2026-11-13。第 1–18 节保留此前范围与证据；幂等复核见[第 16 节](#16-幂等并发事务与重试链路复核)，知识派发与来源补修见[第 17 节](#17-p0p1-遗留项续修知识派发与敏感来源)、[第 18 节](#18-派发与敏感来源链路复核补修)，本轮租约截止修复与提交范围见[第 19 节](#19-索引租约截止与发布前静态复核)。当前仍要求 0020，迁移未应用，本轮没有新增或修改迁移。

原开源研究轮次日期：2026-11-13。**该轮修复 6 项确认缺陷；静态检查通过不代表真实业务、AI 质量或部署已验收。** 未确认新增 P0，完整物理擦除继续 BLOCKED。没有复制第三方源码、Prompt 或 UI，没有引入上游 Runtime、依赖、迁移或基础设施。

状态口径：FIXED 为源码修改完成；PASS 为列明的静态检查通过；VERIFIED 需要对应实际行为证据，本轮没有业务运行 VERIFIED；NOT_RUN 为未执行；BLOCKED 为缺少安全完整性或外部条件；DEFERRED 为明确延期。历史报告的运行证据不作为当前版本验收证明。

## 1. 基线、范围与职责

- 实际仓库为 `support-agent-platform`，分支 `main`，HEAD `49fc85fbb5ba827507e4a6334a3a4daf995beb73`，起始暂存区为空。进入本轮时已有大量未提交修改、删除和未跟踪成果；先保存 268 个现存发布文件的内容与 SHA-256，再按该脏基线审查本轮增量，没有重置文件。
- 已核对根 AGENTS.md、README、P15、两阶段 Finalization、Prompt Quality、Deep Audit、Final Product Acceptance 和上一轮集中修复记录。旧报告保留当时证据，不改写为本轮成果。
- 全量清单与静态扫描覆盖 106 个应用 Python 模块，以及 scripts/migrations 合计 129 个 Python 文件；36 个 TSX、15 个 TS、15 个旧网页/Widget JS、0001–0019 迁移、ORM/API/Schema、依赖锁、Docker/Compose/Nginx/Actions/Pages 和文档。人工深读聚焦下表调用链及本轮差异，不宣称逐分支形式化证明或全项目无缺陷。
- 主代理负责整合、草稿/网关修复、Langfuse/Phoenix 研究和交付；Terra A 负责 Agent/Prompt/RAG/记忆及三个上游；Terra B 负责后端/权限/数据关系与 Dify/LangGraph；Terra C 负责 React/Demo、Chatwoot 及独立复核。最多 4 个同时活动代理，按文件所有权写入；跨模块修改先交接。

| 模块 | 当前实现与审查重点 |
| --- | --- |
| 身份、租户、发布 | dependencies、identity、tenants、public_delivery、widget_identity；成员/访客分离、会话令牌、企业切换、发布/网站版本、当前权限 |
| 客服业务 | conversations、operations、handoff、desk、attachments；人工接管、连续消息、负责人/优先级/标签/SLA、游标/已读、内部备注、工单和通知 |
| AI 与上下文 | autonomy、prompting、agent_turns、chat、memory、user_memory；任务启发式、完整输入预算、摘要来源、个人记忆、证据与最终交付 |
| 知识与文件 | ingestion、retrieval、search、chunk_versions、vector_index、knowledge、storage/s3_storage；有界召回、版本、不可变文件、处理租约及撤权 |
| 模型与工具 | providers、model_runtime、limits/budgets/costs、tool_protocol/runtime、tool_execution/connectors、approvals；静态绑定、授权/审批、幂等、未知结果和结算 |
| 质量与后台 | drafts、traces、answer_feedback、analytics、background、customer_exports、retention/erasure；人工确认、无正文观察、租约、保留与完整擦除阻断 |
| 产品与交付 | React → Adapter、独立 Demo、旧网页/Widget、Worker、CLI、部署与 wheel 声明；请求代次、账号隔离、真实状态和交付边界 |

```mermaid
flowchart LR
  UI[员工 React / 访客 / Widget] --> API[身份、租户、输入与幂等入口]
  API --> Service[客服 / Agent / 草稿服务]
  Service --> Context[筛选历史 / 用户来源摘要 / 授权记忆]
  Context --> Search[授权知识检索 / 当前 Chunk 版本]
  Search --> Gateway[模型能力 / 逐次权限 / 输入、调用与金额上限]
  Gateway --> Provider[有界 Provider / 保守主备]
  Provider --> Tools[静态工具 / Schema / 当前授权与审批 / 业务回执]
  Tools --> Gateway
  Provider --> Verify[来源、原文、版本与当前交付权限复核]
  Verify --> Result[摘录、未验证综合、未解决或待人工草稿]
  Service --> DB[PostgreSQL / FORCE RLS / 持久状态]
  Gateway --> Observe[既有 steps / Trace / 用量 / 人工反馈]
```

## 2. 固定版本的上游源码与许可证

只读访问公开仓库的固定提交、目录树、源码/接口/类型和许可；未运行上游项目。表中是实际选读模块与片段，不是上游全仓安全审计。主代理补读关键实现；源码下载/只读稀疏检出均在本项目外，没有 vendoring。所读源文件未发现覆盖下列结论的额外许可头；这不覆盖未读目录或其依赖。

| 项目与固定 Commit SHA | 实际研究的源码、数据结构或 API | 对应许可边界 |
| --- | --- | --- |
| Chatwoot `1c9991de76419455ce8727de09b33e54c5593645` | [Macro 模型](https://github.com/chatwoot/chatwoot/blob/1c9991de76419455ce8727de09b33e54c5593645/app/models/macro.rb)、`app/controllers/api/v1/accounts/macros_controller.rb`、`app/models/canned_response.rb`、`app/services/conversations/filter_service.rb`、`app/models/message.rb`；账户范围、personal/global、白名单动作、分页与权限基础集合；另只读 enterprise 的 SLA 模型 | [根 LICENSE](https://github.com/chatwoot/chatwoot/blob/1c9991de76419455ce8727de09b33e54c5593645/LICENSE) 的普通目录为 MIT；[enterprise/LICENSE](https://github.com/chatwoot/chatwoot/blob/1c9991de76419455ce8727de09b33e54c5593645/enterprise/LICENSE) 是受限企业许可，未复制或采用该目录代码 |
| Dify `32ee51ca542c10a2c0cec3fb836ef549fc117a22` | [Agent 工具服务](https://github.com/langgenius/dify/blob/32ee51ca542c10a2c0cec3fb836ef549fc117a22/api/services/agent_tool_inner_service.py)、`api/services/app_model_config_service.py`；caller/app tenant 核对、服务端工具运行上下文和按应用类型配置校验 | [LICENSE](https://github.com/langgenius/dify/blob/32ee51ca542c10a2c0cec3fb836ef549fc117a22/LICENSE) 为附加多租户与品牌条件的修改版 Apache-2.0，不能当普通 Apache-2.0 源码移植 |
| RAGFlow `d5cef8388145996a33343190786029733bb98926` | [标题切片实现](https://github.com/infiniflow/ragflow/blob/d5cef8388145996a33343190786029733bb98926/internal/ingestion/component/chunker/title.go) 的标题/列表层级与配置；`internal/service/dataset/search.go` 的 dataset 权限、候选约束和检索入参 | [LICENSE](https://github.com/infiniflow/ragflow/blob/d5cef8388145996a33343190786029733bb98926/LICENSE) Apache-2.0，标题源文件亦有对应许可头。未采用其宽候选参数、问题正文日志或新检索基础设施 |
| FastGPT `d10876f9c047474e62c739e193dc47661fdbadd2` | [多路召回](https://github.com/labring/FastGPT/blob/d10876f9c047474e62c739e193dc47661fdbadd2/packages/service/core/dataset/search/defaultRecall/multiQueryRecall.ts)、`packages/global/core/dataset/search/type.ts`；共同权限/元数据过滤、空交集短路和筛选 Schema | [LICENSE](https://github.com/labring/FastGPT/blob/d10876f9c047474e62c739e193dc47661fdbadd2/LICENSE) 是 Apache-2.0 加商业/标识条件及界面设计声明；所读 packages 文件无单独许可头，未据目录名推断宽松许可 |
| Langfuse `6decf5af5f374c01b56cfc41b60794c8735028bb` | [观察数据结构](https://github.com/langfuse/langfuse/blob/6decf5af5f374c01b56cfc41b60794c8735028bb/packages/shared/src/domain/observations.ts)、`packages/shared/src/domain/scores.ts`、`web/src/features/prompts/server/actions/{createPrompt,getPromptByName}.ts`、`fern/apis/server/definition/prompt-version.yml`；类型/父子关联、Prompt 版本、提交与后续副作用分开、人工评分来源 | [根 LICENSE](https://github.com/langfuse/langfuse/blob/6decf5af5f374c01b56cfc41b60794c8735028bb/LICENSE) 普通目录 MIT；`ee/`、`web/src/ee/`、`worker/src/ee/`、`packages/shared/src/server/ee/` 按 [ee/LICENSE](https://github.com/langfuse/langfuse/blob/6decf5af5f374c01b56cfc41b60794c8735028bb/ee/LICENSE) 受限；本轮所读业务实现位于普通目录 |
| Arize Phoenix `d0b990958abc11a5cbb79fe84fa6153d01a78c3f` | [Span 结构](https://github.com/Arize-ai/phoenix/blob/d0b990958abc11a5cbb79fe84fa6153d01a78c3f/src/phoenix/trace/schemas.py)、`src/phoenix/trace/attributes.py`、`src/phoenix/server/api/types/{Span,SpanAnnotation}.py`、`packages/phoenix-otel/src/phoenix/otel/otel.py`；阶段种类、明确未知状态、注释来源、OTel 适配接口 | [根 LICENSE](https://github.com/Arize-ai/phoenix/blob/d0b990958abc11a5cbb79fe84fa6153d01a78c3f/LICENSE) 为 ELv2；[phoenix-otel/LICENSE](https://github.com/Arize-ai/phoenix/blob/d0b990958abc11a5cbb79fe84fa6153d01a78c3f/packages/phoenix-otel/LICENSE) 为 Apache-2.0。不能用子包许可覆盖根 src；仅参考，不复制 |
| Pydantic AI `db141af6d7c4f215259cb16d6cbf48de73018b76` | [`pydantic_ai_slim/pydantic_ai/_output.py`](https://github.com/pydantic/pydantic-ai/blob/db141af6d7c4f215259cb16d6cbf48de73018b76/pydantic_ai_slim/pydantic_ai/_output.py) 的 OutputSchema、ObjectOutputProcessor、类型到 Schema 和最终验证 | [根 LICENSE](https://github.com/pydantic/pydantic-ai/blob/db141af6d7c4f215259cb16d6cbf48de73018b76/LICENSE) 和 [slim LICENSE](https://github.com/pydantic/pydantic-ai/blob/db141af6d7c4f215259cb16d6cbf48de73018b76/pydantic_ai_slim/LICENSE) 均 MIT；没有引入它的包或输出重试运行时 |
| LangGraph `3183e90eca59850a607d8a4c1b24fa8c5c8a2b69` | [checkpoint 数据结构](https://github.com/langchain-ai/langgraph/blob/3183e90eca59850a607d8a4c1b24fa8c5c8a2b69/libs/checkpoint/langgraph/checkpoint/base/__init__.py)、`libs/langgraph/langgraph/pregel/_loop.py` 的 pending writes、版本与恢复已完成节点的片段 | [checkpoint LICENSE](https://github.com/langchain-ai/langgraph/blob/3183e90eca59850a607d8a4c1b24fa8c5c8a2b69/libs/checkpoint/LICENSE)、[langgraph LICENSE](https://github.com/langchain-ai/langgraph/blob/3183e90eca59850a607d8a4c1b24fa8c5c8a2b69/libs/langgraph/LICENSE) 均 MIT；没有引入编排/checkpoint Runtime |

这些许可核对只用于限定本次研究与零移植决策，不是全部上游依赖的法律合规保证。没有第三方移植文件、提示词或素材，因此没有新增第三方分发清单；本项目及既有依赖授权不变。

## 3. 能力对照与采用决策

| 候选能力 | 分类与本轮决定 | 对照现有实现及落点 |
| --- | --- | --- |
| Chatwoot 收件箱、个人/共享宏 | 仅参考；共享批处理宏 DEFERRED | 已有个人快捷回复/保存视图、负责人、标签、优先级、SLA 和工单；修复现有列表请求竞争与创建防重。共享多动作宏需要服务端权限、逐项状态、幂等、失败回执和审计，未增加半成品入口 |
| Dify Agent 配置/工具边界 | 仅参考 | 已有 Agent 配置版本、发布快照、静态工具、当前租户/授权、Trace；保留本项目更窄的固定服务命令及独立审批，不引入插件 Runtime 或数据库可执行处理器 |
| RAGFlow 文档结构、来源定位 | 仅参考结构设计；来源歧义由本项目重新实现修复 | 已有自然段/标题/页码/表格分隔、generation/修订；本轮补充引用唯一段落与摘要多片段歧义拒绝，不移植 Go 解析器或全量文档平台 |
| FastGPT 多路召回一致过滤、调试 | 仅参考 | 已有 FTS/CJK、pgvector、RRF、有界重排、单点调试/Chunk 历史及来源复核；不新增重复检索入口或无界查询分解 |
| Langfuse Prompt/观察/反馈治理 | 直接借鉴通用的显式版本与状态区分原则，复用现有实现 | `staff.draft` 升至 2，保留静态模板 hash、配置版本、调用和人工反馈；没有增加 Prompt 编辑发布系统或外部观测服务 |
| Phoenix 阶段/未知用量语义 | 适配实现于本项目网关 | 区分已知零次派发和尝试/用量未知，修复 steps→Trace/费用的一致性；没有复制其 Span 代码、OTel exporter 或采集正文 |
| Pydantic AI 类型/输出 Schema | 仅参考 | 当前 Pydantic/JSON Schema 和静态工具绑定已具备；保留最终验证与失败降级，不引入 Schema 修复重试循环 |
| LangGraph 执行恢复 | 仅参考；通用图/自动重试不采用 | ModelCall/ToolExecution、租约、执行回执、一次性审批和业务幂等已持久化；未知结果先协调，不重新执行完成的业务步骤，不声称外部副作用 exactly-once |

没有可证明收益的自动子问题模型、多路扩召回、额外 Reranker 或新业务工具。意图分类仍是显式的本地词法启发式，不能当作已验证语义理解。本轮以修复输入、引用和执行状态为成果，不以新增功能计数。

## 4. 确认缺陷与优先级

| ID / 优先级 / 状态 | 根因及影响 | 修复位置与行为 |
| --- | --- | --- |
| U1 / P1 / FIXED | `contextual_quote` 用首次 substring 定位；同一句出现在不同条件/否定段落时，可能把选中的摘录扩展到错误段落。摘要同一 message 的多个旧片段也会 first-match | `prompting.py`、`services/memory.py`：包含重叠的所有后续匹配都必须完全位于首个段落上下文；否则拒绝。摘要逐一检查同源片段并要求唯一扩展，失败沿 invalid_summary 保留旧水位 |
| U2 / P2 / FIXED | 草稿用最后用户问题，但历史固定 `transcript[:-1]`；末条是人工回复时，当前问题重复进入历史而最新人工回复消失 | `services/drafts.py`、`services/chat.py`：按最后 user 的真实索引拆分；之前的片段作为历史，之后人工原文放独立 `staff_replies_after_question` 字段，避免 role 配对和时间倒置，完整计入输入预算 |
| U3 / P2 / FIXED | 敏感消息直接从草稿 transcript 删除，最新客户问题可能被更早问题替代；新敏感消息也不改变 digest，旧草稿可能继续可用 | `services/drafts.py`：纳入草稿上下文的客户/人工消息若敏感或遮蔽，仅留 ID、role、排除原因，不含正文，参与 digest。最新 user 不可用则明确拒绝生成；较早被排除消息成为历史切分边界，防止后续人工答复错配。React 显示明确中文原因 |
| U4 / P2 / FIXED | 网关持久化 running step 后，Provider 忙/禁用或派发前超时能明确返回 attempts=0，却转抄空 Token；金额/Token 已释放，但费用/Trace 仍显示未知 | `services/model_runtime.py`：仅精确 `attempts == 0` 规范为 0/0、usage_complete=true。None 或实际派发缺 usage 仍未知；失败状态和错误分类不改变，不把“失败”推断为零费用 |
| U5 / P2 / FIXED | 会话列表主动加载/reload 与后台 poll 不共用代次，较旧轮询后返回能覆盖较新队列、状态和排序 | `ChatPage.tsx`：列表加载期间不发新轮询，共享 listEpoch 屏蔽旧响应；保留 AbortController、隐藏页退避和原权限边界 |
| U6 / P2 / FIXED | 新建会话 POST 无服务端幂等键，按钮无创建状态/同步锁，React 更新前快速重复触发可创建多条会话 | `ChatPage.tsx`：同步 ref 锁和创建中禁用，finally 释放。只防同一挂载实例的并发提交；未知结果后的跨刷新/人工重试仍无持久幂等保证，见第 14 节 |

所有修改均由当前源码定位，不来自上游功能数量比较。U1 限制的是引用定位完整性，不证明资料真实或语义正确；U2/U3 的建议仍必须人工审核后才能发送。

## 5. 修复链路、独立复核与兼容性

- U1 同时影响知识引用、摘要读取与更新：含歧义的旧摘要在读取时不再复用；新摘要无效时不推进旧水位；原文、Chunk 和已保存消息不改写。无效回答仍走现有未解决/摘录降级路径，没有再请求模型修复。
- 独立复核发现初稿只从首个段落右边界查重复会漏掉跨边界的重叠匹配，已改为从首个起点 +1 逐次检查。该结论来自逐字符源码推导，没有执行样例或测试。
- U2 初步方案若把后续 assistant 拼到较早历史，会被 `history_rounds` 配对给错误 user；最终用独立原文数组保留时间关系，不改变真实用户问题，不把人工文字提升为知识证据。
- U3 由独立复核继续追踪发现。排除标记只在服务器当前上下文与 digest 中使用，不保存敏感正文副本，也不输入模型；最新问题被排除时在模型调用创建之前拒绝。原消息仍按既有数据保留策略管理。
- 现有 API 允许人工消息元数据带 `redacted`；统一以无正文标记处理，不把被标记的最新 user 静默删除。自动历史遮蔽目前主要发生于非 user 的 AI/草稿来源，二者不混同为已经验证的用户隐私治理。
- U2/U3 仍保留最近 50 条、敏感/来源过滤、会话 digest、当前身份/配置/知识交付复查、人工版本确认与发送幂等。历史片段仍由原完整轮次选择逻辑裁剪，不声称保留全会话；新的必需人工上下文无法容纳时明确拒绝，不截断条件。
- U4 经两位代理核对 Provider 的零尝试与未知尝试路径，并复核 costs/budgets/limits：新行为与原预检拒绝的已知零次语义一致，没有释放未知调用、改价或扩大预算。
- Terra B 只读复核 U1 与 U5/U6；Terra A/C 复核草稿时序和敏感过滤；主代理复核全部本轮差异。最终保留此前 `knowledge_sources` 派发事务绑定、每次主备工具授权检查、文件不可变及消息历史竞争修复。
- 无公共 API、数据库 Schema 或工具契约变化；新增字段只存在于内部 staff Prompt。`staff.draft` 版本 1→2，静态 system hash随模板变化；其余 6 个 Prompt 版本保持，不回填历史记录。
- 旧草稿若此前忽略了敏感/遮蔽消息，重新读取时 digest 将变化并按原机制过期/遮蔽，这是有意保守失效；没有批量修改数据库。干净 transcript 不因该占位策略改变 digest。

## 6. Prompt、Agent 与工具能力

复核全部 8 个模型网关调用位置和 7 个注册 Prompt ID：agent.conversation、agent.knowledge、rag.selection、memory.summary、retrieval.rerank、staff.draft、provider.connection；Embedding 不伪造文本模板。当前注册版本除 agent.knowledge=2、staff.draft=2 外均为 1。

草稿新增指令只解释时间关系、非可信人工数据与不构成执行证明。当前问题和企业职责、证据契约仍分别负责不同层次；不把长历史/工具结果拼入 system，不展示隐藏推理。缺参澄清、简单问题快速结束和复杂问题有界执行沿用现有实现，效果仍 NOT_RUN。

Agent 保留整轮 120 秒、最多 5 次总模型派发（包括摘要/Embedding/重排/主备）及 4 个工具，静态注册/运行时绑定、输入输出 Schema、逐次当前授权、R2/R3 固定命令与必要独立审批、同轮参数重复阻断和持久回执。模型不能注册工具、授予权限、猜测可信资源 ID 或开放 Python/Shell/SQL。

已完成/未知执行不作为新操作自动重试；恢复依靠原记录、状态协调和具体业务幂等。本轮没有新增外部 CRM/订单 Mock，没有把租约协调描述为通用自动恢复。预检提交与真正网络发送之间仍有异步撤权窗口，交付复核继续保留，不能声称已发请求可被事后撤回。

## 7. RAG、知识与记忆

保持现有 PostgreSQL FTS/CJK、单字/多个孤立汉字的有界路径、多知识库授权交集、pgvector 1536 维空间、RRF 和可选完整候选重排；上游的多查询/大候选默认值没有移植。复杂问题不无条件触发额外模型或扩召回。

引用继续使用真实 Chunk UUID、generation/修订、原文与当前授权；U1 新增的是唯一段落门槛，可能使重复措辞资料更多地返回未解决，这是安全取舍，不是召回率提升证明。重复文字在同一完整段落内仍可接受；跨段但语义相同也可能被保守拒绝。没有来源偏移协议，不能猜测模型想引用哪处。

现有切片保留自然边界、标题、页码、列表/表格分隔和有界重叠；未重处理任何现存文档。长表头跨块、多列 PDF、跨段例外及复杂知识冲突仍有限。综合回答继续 `semantic_verified=false`，事实/推断/不确定标签和引用关联不构成语义蕴含证明；无充分证据保持拒答/人工核实和安全摘录降级。

摘要只取用户来源、旧条目重验、合法空选择按既有约定推进；U1 的歧义选择无效时保留水位。个人记忆仍显式同意/保存、本人/企业 RLS、来源版本/有效期、词法相关筛选、预算和逐次撤回检查；工具、助手、内部备注和后续人工回复不会自动变成长期用户事实。不自动写知识库或个人记忆。

## 8. 客服产品与前端

当前闭环入口继续存在：Agent/Provider 配置→知识处理与授权→发布/Widget→访客 AI 问答与引用→追问/工具→转人工→人工期访客连续消息/客服回复→恢复 AI→历史/游标/未读→内部协作/满意度/回答反馈→Trace/运营→个人记忆与保留管理。身份、来源与工具撤权复核在服务端；整体擦除例外仍 BLOCKED。

本轮只改现有工作台与草稿：队列避免旧响应回退，创建请求加在途防重，草稿保留最新人工回复、明确不可生成原因，并用现有 `explain` 显示后台失败分类。没有重复开发快捷回复、保存视图、Chunk 历史、反馈或记忆页面，没有空壳宏、SLA 新引擎或视觉重构。

React 19 / HeroUI v3 / Tailwind v4、既有克制视觉和 reduced-motion 保持。个人草稿/账号/企业通过既有存储键、重挂载和请求代次隔离；浏览器实际操作、滚动/焦点/复制和双端消息并发均 NOT_RUN。

Demo Adapter、虚构数据、重置及 Widget demo 保持不变；正式/Demo 编译别名及产物混入拒绝、Demo CSP `connect-src 'none'` 继续保留。没有执行 Adapter 或用模拟数据冒充真实业务。GitHub Pages 公开入口与手动发布流程保留，未访问或发布当前线上产物，不能确认站点当前内容/可用性。

## 9. Trace、反馈、费用与效率

复用 ModelCall.steps、无正文 Trace、配置与 Prompt 版本、AnswerFeedback；没有新增采集平台。请求受理、上下文/记忆/检索、模型/工具、服务端完成与客户端是否收到继续分别表达；未采集/未知状态不补成功。

U4 使明确零次派发的步骤显示已知 0/0、费用行 `no_external_usage`，与原金额/Token 释放一致；调用仍可失败或超时。未知 attempts/usage/价格不补零；一个调用包含未知步骤时总用量仍未知，已知费用小计独立保留。全零步骤没有计价币种时总额仍可为空，不制造供应商账单。

价格快照、精确模型/端点、金额原子预留、跨日未知占用、主备允许类别及截止时间均未改变。新草稿上下文是完整原文而非缩写，可能占更多预算；不以减少字符或追加 Prompt 宣称省 Token/提速。

性能层面只陈述源码机制：没有新模型调用、Embedding、检索分支或每条消息数据库查询；U5 在列表加载期间跳过后台重复请求，U6 防止并发创建；U1 扫描受现有 Chunk/消息大小及摘要条数上限约束。此前请求内向量复用、批量关联、草稿列表 digest 复用、SSE 有界队列/心跳和文件解析资源限制保留。未测量延迟、资源或准确率，没有百分比结论。

反馈仍是问题→回答/调用→来源→人工分类/状态/修订建议；必须人工确认知识修改，不自动训练或写记忆。没有把结构化评分、模板版本或完整 Trace 当作回答正确证明。

## 10. 数据库、安全与部署影响

本轮没有 ORM/db、迁移、运行角色、权限策略、依赖和部署配置变更。0001–0019 线性链、44 个表、48 个显式索引、37 个 tenant FORCE RLS 声明继续保留；PublicRoute 的公开定位用途与同租户复合关联按既有设计，不机械加策略破坏匿名定位。元数据/离线 SQL 不证明实际库一致或并发安全。

数据关系仍为用户/成员→会话/消息/游标/记忆/协作→调用/工具/草稿/反馈/工单；发布/路由/Widget→访客→会话；知识→文档→代次/Chunk 修订/向量→引用/派生 JSON；文件/附件/导出→本地或 S3→版本/副本/备份。完整图与 0019 升级闸门见 [第一阶段](FINALIZATION_PHASE_1.md) 和 [部署说明](DEPLOYMENT.md)。

个人数据、企业共享会话/知识、审计记录不能按同一所有权删除。RLS 不可见行仍 UNKNOWN；缺少完整主体归属、批准的保留/脱敏政策、跨 JSON/文件版本冻结清单、幂等阶段账本及备份恢复删除抑制，不能证明完整擦除。本轮未解锁任何整体删除，也没有扩大确认集合。

部署静态审查保留 Python 3.11–3.14/PostgreSQL 15+ 声明、Docker 非 root、私有文件、无数据库宿主公开端口、独立迁移凭证、Nginx Host/HTTPS/覆盖代理头/体积限制/SSE 无缓冲，以及 wheel 资源声明。基础 `postgres:17` 不含 vector；现有显式新隔离卷 overlay 使用 `pgvector/pgvector:0.8.7-pg17-bookworm`，不自动替换旧库或启用扩展。镜像存在性/内容、真实权限和升级能力均 NOT_RUN。

Actions 仍只执行静态检查，Pages 仍须手动发布；未触发任何 workflow。Dependabot 配置保持，无依赖安装/升级。第三方授权文件存在不等于全部分发产物合规，当前 CVE/OSV、镜像层和未安装平台包扫描 NOT_RUN。

## 11. 本轮文件、依赖与迁移清单

相对本轮 268 文件脏基线，仅以下文件有增量；不能把整个 Git diff 算作本轮开发：

| 文件 | 本轮增量 |
| --- | --- |
| `src/support_agent/prompting.py` | 引用位置唯一性；staff.draft 版本 2 |
| `src/support_agent/services/memory.py` | 同源多个片段的唯一段落校验 |
| `src/support_agent/services/drafts.py` | 当前问题索引、人工后续上下文、无正文排除标记/digest、删除已被守卫覆盖的死分支 |
| `src/support_agent/services/chat.py` | 可选 staff 原文上下文字段及完整输入预算 |
| `src/support_agent/services/model_runtime.py` | 明确零尝试的用量一致性 |
| `frontend/src/features/chat/ChatPage.tsx` | 列表代次与创建在途防重 |
| `frontend/src/features/chat/ReplySuggestions.tsx` | 后台草稿错误通过现有映射显示 |
| `frontend/src/adapters/errors.ts` | 最新客户问题不可用于草稿的中文解释 |
| `docs/COMPREHENSIVE_AUDIT_AND_UPGRADE.md` | 本报告（新增） |
| `docs/OPEN_SOURCE_REUSE.md` | 固定版本研究记录入口 |
| `README.md` | 本轮交付入口 |

依赖新增/升级 0，锁文件变更 0，迁移新增/修改 0，数据/备份操作 0，测试体系变更 0。P15、Finalization、Deep Audit、Prompt Quality、Final Product Acceptance 和上一轮集中修复报告均保持。

## 12. 实际静态检查与证据

| 检查 | 结果与限制 |
| --- | --- |
| `.venv/bin/python scripts/check.py` | PASS：Ruff lint/format，169 个格式目标；129 个 Python AST，19 项线性迁移、离线 SQL/外键唯一目标/索引名/RLS 声明；脚本不连数据库 |
| `npm run check --prefix frontend` | PASS：tsc --noEmit，无 React 构建或运行 |
| Python 3.11 AST | PASS：129 文件 feature_version=3.11；不是多个 Python 解释器运行矩阵 |
| API / JSON Schema 元数据 | PASS：169 个本模块声明的 Pydantic 类、8 个静态工具字典声明经 JSON Schema 检查；仅导入元数据，未构造业务样例/调用处理器。OpenAPI 为 16 routers、127 paths、174 operations、159 schemas，无应用实例/HTTP |
| PostgreSQL 方言 | PASS：44 表、48 显式索引编译；无 SQL 执行，不能证明实际数据满足约束 |
| Prompt 调用点 | PASS：8 处 complete 均声明 messages/prompt_id，注册 7 ID；staff.draft=2 与本轮模板一致；Embedding 无文本版本 |
| 顶层本地依赖图 | PASS：106 个模块的 AST 直接导入图无环；函数内延迟依赖另作调用链审查，不声称全运行图无环 |
| 依赖锁/许可元数据 | PASS：42 外部 uv 锁包；40 本机精确版本及声明授权文件存在，greenlet/tzdata 未安装。npm 214 锁条目、根直接依赖一致、非根许可字段存在；没有安装依赖或查实时漏洞库 |
| YAML / Shell | PASS：6 个 Compose/Actions/Dependabot YAML 解析；sh -n 检查 local-postgres.sh，未执行脚本或 Compose |
| Actions 固定引用 | PASS：8 处引用/6 个不同 action 为 40 位 SHA；只读核对指定上游仓库提交存在性，不证明 action 内容安全或签名可信，未触发任务 |
| JavaScript / HTML / 发布文件 | PASS：scripts/check_delivery.py 退出 0；269 个发布文件，node --check、静态模块链接（无 evaluate）、HTML 资源、本地 Markdown 链接和已知秘密模式；React 产物/wheel NOT_RUN |
| 安全与权限调用链 | 定点审查模型/工具/历史/草稿/文件交付、固定子进程及动态执行/HTML 注入模式；宽模式命中函数名 retrieval 属误报，没有新增任意执行入口；不等同完整安全证明 |
| 基线保护 / Diff | PASS：10 个基线文件修改、1 个新增报告，无基线文件删除；62 个受保护文件散列不变，HEAD 不变、暂存区为空；git diff --check 及本轮文本行尾检查通过 |

检查只生成元数据或离线声明，没有运行测试、业务样例、Provider/Adapter 探针、API、Worker、服务、数据库或真实模型。静态检查命令用本地已有 `.venv` 与 Node，不因没有 uv CLI 安装工具。

## 13. BLOCKED、NOT_RUN 与后续人工验收

| 状态 | 项目与必要条件 |
| --- | --- |
| BLOCKED | 整体会话/用户/客户/知识完整物理擦除、S3 全版本/副本/对象锁/备份：需批准的主体/共享归属和留存规则，RLS 下完整枚举证明，跨介质冻结清单、幂等恢复账本及备份恢复抑制；不绕过 RLS 或使用超级用户 |
| BLOCKED | 外部 CRM/订单/通知副作用的通用恢复：缺少获准数据源、服务契约、审批/幂等/回执及结果核对，不能用 Mock 代替 |
| NOT_RUN | 模型意图/规划/工具选择、复杂中文/指代/冲突/多文档综合、真实 Token/费用/时延；须先明确 Provider、模型、Endpoint、隐私和费用上限授权 |
| NOT_RUN | 数据库迁移应用、RLS 行为、约束升级、锁/并发、租约/进程中断、文件/S3/导出恢复；须另授权全新隔离库/路径/卷、合成数据和具体人工操作 |
| NOT_RUN | React/Widget/访客/人工双端、草稿新输入和错误提示、Demo 重置/隔离/CSP、线上 Pages；须单独浏览器人工验收，不创建自动化套件 |
| NOT_RUN | 测试、构建、服务、容器、真实连接诊断、VPS、wheel/镜像实际产物、推送/发布/部署；本轮均禁止且未执行 |
| NOT_RUN | 当前漏洞公告全覆盖、镜像层扫描、二进制分发授权、Action 签名和供应链安全；提交存在性不替代这些证据 |

未来人工验收可以围绕重复引用定位、末条人工回复、最新敏感客户消息、零尝试/未知尝试、列表乱序响应和双击创建逐项保留实际证据；只有获得对应明确授权后开展，不把人工项目包装为测试套件。本轮没有为这些场景保存夹具、测试代码或执行样例。

## 14. 遗留技术债与成熟度

- **原轮 DEFERRED → 续修 FIXED（源码）**：创建会话持久幂等已按第 15 节补齐；新增迁移未应用，并发及中断恢复未作运行验收，不能将其标记 VERIFIED。
- **DEFERRED**：共享多操作客服宏、通用 Agent checkpoint/自动恢复、多查询语义规划；当前需求已有窄能力，新增须证明收益并完整治理权限、回执和失败。
- **DEFERRED/NOT_RUN**：通用语义验证、复杂条件与跨段上下文、长表和多列 PDF、词法记忆漏选、超长摘要源的可恢复分片、供应商账单对账；不能用本轮定位/预算改进代替真实评估。
- 引用歧义现在保守拒绝；敏感识别仍是有限模式，不能当完整 DLP。较早被排除消息之前的草稿历史会被舍弃，当前客户问题和可用后续人工消息优先，仍须人工核实上下文。
- 运行步骤提交后的知识依赖是保守的派发准备记录，不证明 Provider 已收到；attempts=0 可能保留来源依赖。没有为减少误失效而删除安全依赖，预检与网络之间的异步撤权窗口仍保留明确边界。

当前判断为：**有界运行、权限与来源治理的源码路径继续完善，本轮确认缺陷已完成修复并进入静态交付；真实可用性、AI 效果和生产成熟度尚未验收。** 不宣称所有已知风险消失。完成后停止，等待用户审阅；没有提交、推送或部署。


## 15. 续修：会话创建服务端幂等与客户端恢复

2026-11-13，在当前 `main` / `49fc85fbb5ba827507e4a6334a3a4daf995beb73` 及 269 文件脏基线继续。执行前保存本轮文件快照，未重置或覆盖其他修改；本轮不启用子代理。优先处理 U6 的服务端缺口及其客户端契约，没有扩展模型、检索或删除范围。

### 修复与契约

| 状态 | 缺陷与改动 |
| --- | --- |
| FIXED / U6 | 原员工创建服务直接插入随机 ID，会话缺少持久请求身份。现在 `ConversationCreate.idempotency_key` 为必填 UUID；按企业 + 创建人 + 键持久去重，输入摘要基于版本 1 及规范化 subject/channel；同键不同输入 409，同输入返回同一会话当前状态，不恢复创建时字段 |
| FIXED / U6 | 先沿用 locked_staff_context 的授权门及 Session/成员/企业复核，再拿请求范围事务锁；创建、请求身份与首次审计原子提交，唯一约束兜底。重放记 conversation.create_replay，不伪造第二次创建审计；无输入正文/请求键/摘要复制到审计 |
| FIXED / U6 | React 与旧网页复用现有 requestIdentity/sessionState，未确认键按 mode/企业/用户/输入摘要分别保存；修改标题再改回仍可复用。同步在途锁在异步摘要之前设置；React 创建期间禁用标题输入，创建按钮和 submit 处理器条件一致；旧界面也有同步锁 |
| FIXED / U6 | 仅收到成功创建响应后清键，不因超时/未知结果换键或自动重试。正常标签页存储下刷新后重新提交相同输入仍用原键；存储不可写时沿用内存回退并在请求失败时明确提醒不要刷新、先核对列表 |
| FIXED / U7 | 旧网页 storage.set 失败时新键只在内存，get 恢复可读后可能返回旧盘值；remove 失败时已确认旧键也会重现。同步 React 已有 volatile 集合与删除标记，避免这两条路径；不移动或删除其他存储内容 |
| FIXED / 契约 | Demo 独立模拟必填键、输入冲突、当前状态重放及虚构请求收据；记录只在本地 Demo state，不返回内部收据、不访问 API/数据库/模型。删除通用 POST 中已不可达的会话默认分支；管理信息声明同步 0020 |

服务端不从当前可变标题倒推原始输入，不以请求键代替授权；不同创建人使用同一键是独立范围，不能由此读出他人的会话。每次重放均走现有 FORCE RLS 和当前员工授权。ConversationOut 字段不变，不公开内部键/摘要；首次与重放均沿用 201。API 缺键返回 422，这是有意的输入契约变更，外部调用方必须升级，不提供不受保护的隐式随机键降级。

### 数据和升级影响

仅新增 [0020_conversation_idempotency.py](../migrations/versions/0020_conversation_idempotency.py)：两个可空列、一个复合唯一约束和一个成对非空/摘要格式 CHECK；44 张表、48 个显式索引及 37 张租户 RLS 表数量不变（唯一约束的数据库支撑索引另计）。0001–0019 内容不变，无历史回填，不推测旧请求身份。访客创建依然走独立认证入口，新增列保持双 NULL；没有给访客开放员工创建或重放。

当前预期 revision 改为 0020。新旧代码与数据库必须协调升级，不能混跑或跳过 head 检查。迁移索引创建会有扫描及锁开销，不能声称无停机；操作员须另行审查、备份、排空并取得授权。运行角色不增加 DDL/BYPASSRLS 等权限。0020 的 downgrade 明确阻断，防止无审查丢弃已接受请求身份。详细契约与保留边界见[部署说明](DEPLOYMENT.md#会话创建幂等升级0020未执行)。

幂等身份随会话保留，独立于可到期删除的审计，不新增 TTL 或后台清理。将来物理删除必须先明确幂等墓碑及删除后重放规则。全部完整擦除、S3 版本/副本/备份清理继续 BLOCKED，RLS 不可见数据继续 UNKNOWN；擦除、保留服务本轮未改。

### 本轮增量与静态证据

相对 269 文件基线，本轮仅修改 13 文件、新增 1 文件，无基线文件删除：

- 服务端：schemas.py、models.py、db.py、services/conversations.py，新增 migrations/versions/0020_conversation_idempotency.py。
- React/Demo：frontend/src/features/chat/ChatPage.tsx、frontend/src/adapters/demo.ts、frontend/src/adapters/errors.ts。
- 旧界面：src/support_agent/web/chat.js、api.js、storage.js。
- 文档：README.md、docs/DEPLOYMENT.md、本报告；其他历史报告保持原证据。

没有新增依赖、锁文件或测试体系；0019 及以前迁移、其他服务、RLS、运行角色和配置未改。未提交、推送或部署。

| 检查 | 结果 |
| --- | --- |
| .venv/bin/python scripts/check.py | PASS：Ruff lint/format，171 个格式目标；130 Python AST、20 个线性迁移、完整离线 SQL/RLS/FK/唯一目标/索引名声明。运行行为明确 NEEDS_RUNTIME_VERIFICATION |
| npm run check --prefix frontend | PASS：tsc --noEmit，无构建 |
| API/JSON Schema 元数据 | PASS：ConversationCreate 必填 UUID、POST 请求体必填、ConversationOut 无内部键/摘要；仅元数据导入和 OpenAPI 生成，无处理器调用 |
| PostgreSQL DDL / 0020 离线 SQL | PASS：44 表及显式索引方言编译；0019→0020 SQL 仅加两列、约束和 Alembic revision 更新，无 RLS/授权变更；无 SQL 执行 |
| Python 3.11 AST | PASS：130 文件，feature_version=3.11；无业务样例或运行时探针 |
| JS/资源/文档与已知秘密模式 | PASS：scripts/check_delivery.py 退出 0；270 个发布文件，node --check、静态模块链接（无 evaluate）、HTML 资源、本地 Markdown 链接与已知秘密模式；React 产物/wheel NOT_RUN |
| Git / 基线保护 | PASS：13 个基线文件修改、1 个新增迁移，256 个基线文件散列不变，无文件删除；历史迁移/锁文件/其他报告不变，HEAD 不变、暂存区为空；git diff --check 与本轮文本空白检查通过 |

### 未验收与保留限制

- NOT_RUN：实际数据库迁移、运行角色、并发排队/唯一冲突、事务中断/提交结果未知、撤权和锁顺序运行行为；需另行授权新隔离库及具体人工操作。
- NOT_RUN：React/旧网页刷新、存储受限恢复、账号切换、Demo 请求重放及重置、真实浏览器交互；没有执行 Adapter 或业务样例。
- NOT_RUN：测试、构建、服务、数据库、模型、VPS、推送/发布/部署。本轮只给出源码和静态声明证据，没有 VERIFIED 运行结论。
- 客户端必须复用同一个操作键。清理浏览器存储、显式退出登录（既有 pending 清理）、关闭标签页或跨设备新建操作无法恢复原键；不按相同标题永久合并独立意图。错误不会被自动补发，不能把服务端持久约束宣传成客户端任意换键也绝不重复。
- 上一轮其余模型效果/语义验证、长表/跨段条件、摘要分片、外部业务恢复和供应商对账仍缺少明确可证明的通用修复或必要授权，保持既定 DEFERRED/NOT_RUN/BLOCKED，不用增加 Prompt、无界召回或临时框架掩盖限制。


## 16. 幂等并发、事务与重试链路复核

2026-11-13，在 `main` / `49fc85fbb5ba827507e4a6334a3a4daf995beb73`、270 文件脏基线上继续；修改前保存内容与散列，无子代理、无重置。复核创建路由→Schema→授权门→请求锁→查重/插入→审计→get_db 提交，以及 React/旧网页→存储→API Client→JSON/SSE→清键链路；其余历史源码成果保留。

### 确认缺陷与修复

| 编号 / 状态 | 根因与源码修复 |
| --- | --- |
| I1 / P1 / FIXED | 应用未声明事务隔离级别，依赖数据库默认。若默认 RR，认证查询已经建立旧快照，请求锁释放不刷新快照，后续查重可能唯一冲突、权限复核也可能读旧状态。db.py 显式 READ COMMITTED，维持锁后重新读取的设计前提；导出已有的独立 RR 事务未改 |
| I2 / P1 / FIXED | locked_staff_context 在请求锁等待前完成校验；授权门阻止并发撤销，却无法停止 Session 自然到期。取得请求锁后再次 resume_context，再查重/写入；过期即拒绝，保持授权门→请求锁顺序和原事务 |
| I3 / P2 / FIXED | React 离开页面后创建响应仍可返回，原先先清键、再看 alive，导致未展示结果的操作丢失稳定重试身份。当前页面/旧 ctx 校验移到清键之前；迟到结果不清键、不清标题、不更新 UI |
| I4 / P2 / FIXED | 泛型 API 返回值没有运行时结构验证，成功但空/不完整 JSON 会先清键、再在打开详情时失败。两个创建入口现在确认合法会话 UUID、企业和创建人匹配后才清键；不符保持未知及原键，不渲染该会话。该检查不替代服务端授权 |
| I5 / P2 / FIXED | 旧界面把 POST、列表刷新和详情加载放在同一失败分支；GET 失败看起来像未创建，且列表失败阻止打开。明确通知已确认创建；列表失败仍尝试详情，后续失败不再当作创建失败，ctx 失效后不再启动详情读请求 |
| I6 / P1 / FIXED | SSE 终态后 readEvents 的 finally 仍 await reader.cancel；期间切换账号/取消后，原 React Client 可正常返回旧终态；两个 Client 也未统一检查调用方取消。API Client 在 JSON/Blob/事件与最终返回处复核取消/代次，React SSE 释放流后补复核，避免过期成功结果清除人工/AI 消息请求键或更新旧状态 |

I1 的快照推导依据 [PostgreSQL 事务隔离](https://www.postgresql.org/docs/current/transaction-iso.html)和 [SQLAlchemy 隔离参数](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#transaction-isolation-level)，不是运行验证或“数据库曾配置错误”的断言。额外锁后身份校验会增加有界数据库读取，没有测量或宣称性能提升。

### 并发与权限结论（源码审查）

| 路径 | 当前约束与边界 |
| --- | --- |
| 同企业/创建人/键并发 | 同一事务请求锁串行化；RC 下第二个查询看先提交记录；同摘要返回原会话当前状态，不改状态/负责人；不同摘要 409。唯一约束独立兜底，哈希锁冲突只会额外串行，不扩大查重范围 |
| 不同企业/创建人 | 请求锁键和查重条件都含二者，created_by 取服务端上下文，tenant_id 继续 FORCE RLS；UUID 键不授予读权限。访客上下文在授权门入口拒绝，公开创建仍走原独立路径 |
| 撤权/到期 | 用户/企业授权门先于请求锁；排在撤销提交之后的请求重验身份；已经持门的命令与撤销串行。锁后补自然到期复核，不声称到期或取消可撤回已提交命令 |
| 插入/审计/序列化失败 | create 不自行 commit，get_db 的 function scope 先提交再发送响应，异常回滚；审计和请求身份同事务。本机已安装 FastAPI routing.request_response 与 dependencies.utils 的退出栈源码确认该顺序，未运行路由 |
| 提交成功但响应丢失 | 客户端保留原键并显式重试；记录独立于可到期的审计保留。连接故障可能令提交结果未知，服务端不自动重试，也不凭异常释放客户端身份 |
| 页面离开/取消/终态释放 | 未被当前页面确认的创建响应保留键；SSE 最终返回前复核代次/取消。停止接收不代表服务端停止或回滚，终态需用原记录核对 |
| 已确认 POST 后 GET 失败 | 已创建与后续加载分别提示；不生成新的 POST、键或自动补发。正常存储下同输入的未决键继续支持刷新重试；关闭标签页、退出清理、跨设备仍不保证找回键 |

数据库实际隔离、锁等待/死锁、断连提交、RLS、撤权与双端行为均仍 NOT_RUN。Schema、ORM、0001–0020、FORCE RLS、角色与依赖本轮不变，未新增迁移，也未应用 0020。不能把本表标记为并发 VERIFIED。

### 本轮文件与检查

仅改动 8 个基线文件，无新增/删除：src/support_agent/db.py、services/conversations.py、web/api.js、web/chat.js，frontend/src/adapters/api.ts、features/chat/ChatPage.tsx，docs/DEPLOYMENT.md 和本报告。其余 262 个基线文件保持；无依赖/锁文件/测试体系变化，HEAD 不变、暂存区为空。

| 检查 | 实际结果 |
| --- | --- |
| Ruff / AST / 离线迁移 | PASS：scripts/check.py，171 格式目标、130 Python 文件、20 线性迁移及离线 SQL/RLS/FK/唯一目标/索引声明；未连数据库 |
| TypeScript | PASS：最终源码 npm run check --prefix frontend 退出 0，仅 tsc --noEmit |
| 元数据、源码与发布检查 | PASS：目标 OpenAPI/JSON Schema 必填 UUID 与私有字段排除；44 表/48 显式索引 PostgreSQL 编译、37 RLS 声明、130 文件 Python 3.11 AST；AST 确认锁后 resume、无 create 内 commit 及显式 RC。check_delivery.py 退出 0，270 发布文件的 JS 语法/静态链接（无 evaluate）、HTML/本地文档链接及已知秘密模式通过；React 产物/wheel NOT_RUN |
| Git / 基线保护 | PASS：8 个基线文件修改、262 个文件散列不变，无新增/删除；所有迁移、ORM、Schema、RLS/preflight、锁文件及其他报告不变；HEAD 不变、暂存区为空，git diff --check 与修改文本空白检查通过 |

本轮同时处理了报告中消息取消/过期响应的源码缺口 I6。语义验证、长表/跨段条件、词法记忆效果、超长摘要分片、外部业务恢复及账单对账仍缺少可证明的通用修复或必要证据，保持 DEFERRED/NOT_RUN/BLOCKED；未靠扩大召回、额外模型或新框架替代。完整物理擦除、S3 版本/副本和备份清理继续 BLOCKED，RLS 不可见数据 UNKNOWN。

所有运行验收、测试、构建、服务、数据库、模型、VPS、提交/推送/部署均未执行；本轮仅交付源码修复与静态证据，完成后停止等待审阅。

## 17. P0/P1 遗留项续修：知识派发与敏感来源

2026-11-13，以 main / `49fc85fbb5ba827507e4a6334a3a4daf995beb73` 及当前 270 文件脏基线继续；修改前保存内容及散列。未重复实现第 15–16 节会话幂等。针对报告中的间接数据交付、未知执行结果和知识撤权边界，复核模型网关、金额/Token 预留结算、工具授权与审批、后台索引、检索/引用、摘要和个人记忆、历史与导出调用链；没有重新宣称全项目无缺陷，也没有执行这些业务函数。

### 确认缺陷

| 编号 / 优先级 / 状态 | 根因、修复和边界 |
| --- | --- |
| K1 / P1 / FIXED | `vector_index.process_one` 读取已发布 Chunk 后提交，再把其原文交给 Embedding；没有将 Chunk ID 传给网关。后台调用的知识依赖为空，故文档在两事务之间撤回、重处理或修订时，派发前无法校验该来源，结果发布复核无法收回已外发内容。现传入 `knowledge_sources=(cid,)`，复用派发事务内的来源绑定、当前授权/发布/generation/当前修订校验。失败走原预检拒绝与 FAILED 记录，不发 Provider、不预留费用；原文、索引版本、租约和显式重试规则不变 |
| K2 / P1 / FIXED | `reference_is_safe` 仅检查注入模式；已有凭证模式检查用于摘要/记忆/索引，却未覆盖词法/CJK 及向量结果、知识工具和历史引用。已发布的含已知凭证 Chunk 因而仍可能进入模型输入或摘录回复。复用 `memory.sensitive` 加入统一来源筛查；`current_chunks` 同样过滤不安全原文，使既有回答/缓存工具结果的当前来源复核也拒绝该来源。只阻断交付，不删除或修改文档、Chunk、消息及向量 |

没有确认新增 P0；此结论不证明不存在 P0。K1 不消除短事务提交至外部网络派发之间的异步撤权窗口，不能声称已派发内容可撤回。K2 是保守的已知模式筛查，可能排除示例文本；不能保证识别任意隐私数据、变形凭证或提示词注入。具有原文编辑权限的人员仍可通过知识管理修订来源；本轮没有扩大编辑、访客或运行角色权限。

### 调用链与兼容性

- K1：后台 `background.model_call` 初始化来源版本 → 网关同事务 bind → `delivery_error` → `current_citations` → `current_chunks(current_only=True, lock=True)` → 既有金额/Token 预留 → 提交 → Provider。来源失效在预检处拒绝，后续失败记录不包含原文。付费结果未知仍保留既有预留，不自动重试。
- K2：FTS/CJK、向量召回、重排候选、知识工具和新引用复用统一筛查；历史消息、重放、草稿及客户导出的当前来源复核经 `current_chunks` 失效。受影响的旧回答/工具结果可能被现有交付逻辑遮蔽或拒绝，这是有意的安全失效，不回写历史内容。直接的原文管理权限与知识对话交付权限继续区分。
- 没有新增调用、扩大候选范围或加入 DLP/模型服务；复用已编译的模式。没有性能测量，不声明提升比例。
- API、ORM、0001–0020、FORCE RLS、锁顺序、Provider/工具契约、Prompt 版本与依赖保持；无升级操作，0020 仍未执行。会话幂等与客户端取消/迟到结果成果保留。

### 文件与静态证据

本轮仅修改 `src/support_agent/services/vector_index.py`、`src/support_agent/retrieval.py` 和本报告；其余 267 个基线文件保持。没有新增/删除文件，HEAD 不变、暂存区为空。

| 检查 | 实际结果 |
| --- | --- |
| Ruff / AST / 离线迁移 | PASS：`scripts/check.py` 退出 0，171 格式目标、130 Python 文件、20 线性迁移及离线 SQL/RLS/FK/唯一目标/索引声明；未连接数据库 |
| TypeScript | PASS：`npm run check --prefix frontend` 退出 0，仅 `tsc --noEmit`；前端未修改 |
| 来源与元数据 | PASS：AST 核对索引调用传递具体 cid、网关 bind/来源复核在预留和 Provider 前、统一筛查用于当前来源返回；106 应用模块 Python 3.11 AST，44 表/48 显式索引 PostgreSQL DDL 编译、37 RLS 声明。没有执行检索、Worker、Provider 或业务样例 |
| 交付与工作区 | PASS：`scripts/check_delivery.py` 退出 0，270 发布文件的 JS 语法/静态模块链接（无 evaluate）、HTML/本地文档链接及已知秘密模式；`git diff --check`、本轮文本空白及基线散列核对通过 |

### 未验收与遗留

- NOT_RUN：撤回/修订与派发的实际并发、拒绝后的索引状态、历史遮蔽、RLS/约束/迁移、数据库隔离和运行角色、检索效果及性能；需另行授权隔离人工验收。
- NOT_RUN：测试、构建、服务、数据库连接/操作、真实模型、浏览器、VPS、CI/Pages、推送及部署；没有业务运行 VERIFIED 结论。
- BLOCKED：完整会话/用户/知识物理擦除、S3 全版本/副本/备份清理；RLS 不可见数据仍 UNKNOWN。主体归属/留存、冻结清单、完整枚举与恢复账本缺口未因本轮筛查而解除。
- DEFERRED/NOT_RUN：通用语义验证、复杂条件与长表、超长摘要可恢复分片、词法记忆效果、共享多操作宏/通用 checkpoint、外部副作用恢复及供应商账单核对。当前没有足以支持安全通用实现或效果验收的证据，不以新增框架、扩大召回或放宽权限代替。

本轮交付后停止，等待审阅；不自动进行运行验收或发布。

## 18. 派发与敏感来源链路复核补修

2026-11-13，继续以 main / `49fc85fbb5ba827507e4a6334a3a4daf995beb73`、270 个现存文件为基线，修改前保存内容与散列；保护全部既有未提交修改，无子代理。聚焦第 17 节 K1/K2，未重复实现会话幂等。复核后台索引 → 模型网关 → 当前来源/索引授权 → 预留/Provider → 结果发布，以及 FTS/CJK/向量 → 重排/引用 → 历史/草稿/交接/客户导出链路；补读费用预留、个人记忆和无正文 Trace，未执行业务函数。

### 本轮确认缺陷

| 编号 / 优先级 / 状态 | 根因与源码修复 |
| --- | --- |
| K3 / P1 / FIXED | K1 校验了 Chunk 当前修订/generation、发布与知识授权，但索引启用、版本、租约和管理员身份只在前一事务读取、结果发布时复核。两事务间索引被禁用/重配、租约被替换或提交人降为成员时，旧任务仍可能派发付费 Embedding。创建后台 ModelCall 时持久绑定索引 ID/version/lease_token；每次后台 Embedding 派发在来源锁后取得同租户索引锁，再复核管理员与 Session、索引状态/版本/租约及到期、Agent、请求人/原 Session、模型和精确 Endpoint。不符走既有 preflight denied，尚未进入单次费用/Token 预留及 Provider |
| K4 / P1 / FIXED | K2 只检查 Chunk 正文，检索结果及引用另带文件名和 section；上传允许这些字段包含已知凭证模式，章节标题还会延续至正文已不含标题的切片，故历史引用、交接来源等仍可能泄漏这些字段。reference_is_safe 增加可选文件名/章节字段，FTS、CJK、向量候选及 current_chunks 均传入完整来源字段，统一保守筛查；既有正文调用契约仍可用。不安全来源从新召回及历史交付复核中失效，不修改保存的原文、引用、消息或向量 |

没有确认新增 P0，此结论不证明全项目不存在 P0。K3 和 K4 均为源码修复，不是实际并发或泄漏拦截 VERIFIED。

### 事务、交付及兼容性复核

- 后台索引派发顺序为既有身份授权门 → ModelCall → Agent → 来源 KB/Document → KnowledgeIndex → 单次金额/Token 预留 → 提交 → Provider。ensure_dispatch 放在原来源复核之后，不先锁索引再反向锁来源；管理员/Session 校验在索引锁等待后重新读取。索引锁与配置/排队/租约更新串行，授权门继续与账号/成员撤销串行。事务提交至网络派发后的异步撤权窗口仍存在，不能追回已外发内容。
- 绑定仅增加后台 ModelCall.result 的服务端索引快照，不含文档正文或凭证；没有 API/ORM/迁移/权限变更。缺少或格式无效的旧索引快照拒绝派发，不猜测当前索引、不自动恢复未知付费调用。前台 query_embedding 仍沿原搜索调用路径，不要求后台租约或管理员；本轮没有把后台身份条件施加给访客查询。
- K1 的具体 Chunk 绑定及当前修订复核保留；派发期间撤回/修订后的结果发布仍走原二次校验。失败保留原索引/调用错误与审计，租约不符时不覆盖后来任务，未知费用预留不改为零。
- current_chunks 同时服务历史 current_citations、缓存 knowledge_search 工具结果、草稿来源与反馈来源；会话历史再供访客交付及客户导出/缓存下载复核，人工交接包也调用 current_citations。新模型输入/草稿使用当前修订；历史交付仍允许原有有效谱系内的不可变旧修订，K4 增加来源字段筛查，没有将历史追溯机械改成最新文本。
- 原文管理/修订权限保持，筛查只用于知识参与召回及相关交付。模式可能排除凭证示例或标题；不提供通用 DLP、语义注入检测、任意个人信息分类保证。没有扩大召回候选、增加模型调用或依赖，没有性能比例声明。
- 对报告其他 P0/P1 遗留，核对了无正文 Trace、历史导出复核、个人记忆来源和未知费用跨窗口保留；未发现足以直接修复的新增高置信缺陷，保持既有实现，不引入推测性改造。外部账单对账、语义质量与完整擦除所缺证据仍不能由源码补齐。

### 本轮文件与静态检查

仅修改 5 个基线文件：src/support_agent/services/vector_index.py、services/model_runtime.py、services/search.py、src/support_agent/retrieval.py 和本报告；其余 265 个基线文件不变，无新增/删除。所有迁移、ORM、RLS、Schema、前端、依赖与锁文件及此前其他报告保持；HEAD 不变、暂存区为空。

| 检查 | 实际结果 |
| --- | --- |
| Ruff / Python AST / 离线迁移 | PASS：scripts/check.py 退出 0，171 格式目标、130 Python 文件、20 个线性迁移及离线 SQL/RLS/FK/唯一目标/索引声明；没有数据库连接 |
| TypeScript | PASS：npm run check --prefix frontend 退出 0，仅 tsc --noEmit；前端未修改 |
| 调用顺序与元数据 | PASS：AST 列出派发来源绑定/复核、ensure_dispatch、预留及 Provider 的位置，四处完整来源字段调用；106 应用模块 Python 3.11 AST，44 表/48 显式索引 PostgreSQL DDL 编译、37 RLS 声明。仅解析源码、导入声明元数据和编译，不运行 Worker、检索或 Provider |
| 发布与基线 | PASS：scripts/check_delivery.py 退出 0，270 发布文件的 JS 语法/静态链接（无 evaluate）、HTML/文档本地链接及已知秘密模式检查；git diff --check、本轮文本空白及散列比对通过 |

NOT_RUN：索引禁用/重配、管理员降权、Session 到期与派发的真实竞态，索引/调用失败状态、历史与缓存遮蔽、RLS/数据库行为、迁移应用和模型效果；测试、构建、服务、数据库连接/操作、浏览器、Provider/Adapter 执行、真实模型、VPS、CI/Pages、提交、推送及部署均未执行。静态检查不能确认实际可用性。

BLOCKED：完整会话/用户/知识物理擦除、S3 全版本/副本/备份清理；RLS 不可见数据 UNKNOWN，不绕过 RLS、不扩大角色权限。外部副作用恢复/供应商账单对账、通用语义验证、长表和复杂上下文等原有 DEFERRED/NOT_RUN 边界保持。

本轮交付后停止，等待审阅；不自动进行运行验收或发布。

## 19. 索引租约截止与发布前静态复核

2026-11-13，在 main / `49fc85fbb5ba827507e4a6334a3a4daf995beb73` 的 270 个现存文件基线上继续；修改前保存内容及散列。核对第 18 节索引快照/租约/身份、来源字段筛查与历史交付，补读 Provider 超时、金额/Token 预留、工具缓存与报告遗留项。没有子代理或业务函数运行。

| 编号 / 优先级 / 状态 | 根因与源码修复 |
| --- | --- |
| K5 / P1 / FIXED | K3 在锁内确认索引租约尚未到期，但 Provider 的执行期限只取请求期限及 ModelCall 租约；预检等待后，后台 Embedding 仍可能获准执行到索引租约之外。ensure_dispatch 返回已锁定的 lease_until，网关将其剩余时间转换为 monotonic 截止时间，与原请求期限取较早值。既有预留前检查和提交后、Provider 前检查共享该期限：等待会消耗租约，剩余不足 1 秒不派发，否则 Provider 超时不超过剩余整秒 |

K5 没有延长索引/ModelCall 租约、增加重试或放宽审批。派发前耗尽沿现有 attempts=0 / 已知零用量结算；已派发后超时/断连仍保留未知用量及费用，不因租约到期推断为零。时钟跳变、进程终止延迟、供应商是否继续执行及实际竞态未验收；不能保证到期撤销上游处理或外部 exactly-once。

### 复核结果与遗留边界

- PASS（源码审查）：索引快照缺失/无效拒绝，tenant/Agent/请求人/原 Session/管理员、启用/版本/租约 token 与时效、模型和 Endpoint 检查保留；来源检查仍先于索引锁，未改变锁顺序、来源绑定和结果发布复核。
- PASS（源码审查）：FTS、CJK、向量和 current_chunks 均传入正文、文件名及 section。历史 current_citations、缓存知识工具、草稿、交接与会话历史/访客/客户导出复核继续经过该入口；本轮未确认新的字段绕过，不重复修改第 18 节。原文编辑权限与原始历史保持，已知模式筛查仍不是完整 DLP。
- 复核费用预留/Token 结算及 Provider 固定单次请求路径，未确认其他可直接修复的 P0/P1；这不是全项目无缺陷证明。语义验证、长表/复杂上下文、通用外部副作用恢复和供应商账单对账仍维持原 DEFERRED/NOT_RUN/BLOCKED，未用扩大召回、额外模型或新框架替代。
- BLOCKED：完整会话/用户/知识物理擦除、S3 全版本/副本/备份清理；RLS 不可见数据 UNKNOWN，没有绕过 RLS 或扩大角色权限。
- NOT_RUN：测试、构建、服务、数据库连接/查询/迁移应用、真实模型、浏览器、VPS、Pages 部署及真实业务/并发行为。没有业务运行 VERIFIED 项。

## 20. 2026-11-16 源码与静态检查续修

- **FIXED**：文档解析结果原先只检查处理状态与 token；解析后等待锁或执行延迟超过租约时，即使任务已过期，只要尚未被接替仍可能写回。现在取得知识库与文档锁后同时检查租约存在且未到期；失效返回 `document_changed`，原记录保留，过期任务可由显式重新处理接替。
- **PASS（静态）**：Ruff 检查与格式、130 个 Python 文件 AST、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 语法与模块链接；44 张 ORM 表及 48 个索引 PostgreSQL 方言编译。隔离空环境仅生成 Alembic 离线 SQL，核对 37 张表 RLS 声明及 147 个 ORM 外键唯一目标；没有读取现有 `.env` 或连接数据库。
- **范围与限制**：本轮核对了认证/租户、知识处理、Agent 来源及工具执行、Provider 与预算、导出/附件、Demo 消息、部署和 CI 的相关路径；项目其余路径尚未逐行完成深度审查。租约竞争、迁移/RLS 实际行为、浏览器及真实模型均 NOT_RUN；完整删除继续 BLOCKED。未运行测试、构建、服务或部署，未提交推送。

### 本轮增量、静态证据与 Git 交付

本轮业务改动仅涉及 services/vector_index.py、services/model_runtime.py 和本报告；暂存检查另发现 docs/DEEP_AUDIT_REPORT.md 原有末尾空行，移除该空行后，另外 266 个基线文件保持，无新增/删除。API/ORM/迁移/RLS/前端/依赖不变。此前未提交的阶段成果仍为当前代码依赖，不能只将本轮网关片段提交到缺少相关服务的旧 HEAD。

| 静态检查 | 结果 |
| --- | --- |
| Ruff / AST / 离线迁移 | PASS：scripts/check.py 退出 0，171 格式目标、130 Python 文件、20 迁移及 SQL/RLS/FK/索引声明；没有连接数据库 |
| TypeScript | PASS：npm run check --prefix frontend 退出 0，仅 tsc --noEmit |
| 元数据与调用链 | PASS：106 应用模块 Python 3.11 AST、44 表/48 显式索引 PostgreSQL DDL 编译、37 RLS 声明；AST 核对索引检查和四处完整来源字段调用，源码核对截止时间沿用至 Provider 前 |
| 发布与差异 | PASS：scripts/check_delivery.py 的 270 文件已知秘密模式/本地链接、JS 语法与静态链接（无 evaluate）、HTML 资源检查；git diff --check、本轮散列与空白核对 |

用户本次明确授权提交和推送：交付范围为此前相关阶段成果与本轮租约修复，保留原文件内容并核对暂存树，不重置或丢弃已有成果；使用普通提交及非强制 main 推送，不执行部署。已核对 main 远端起点为同一旧 HEAD；当前 push 工作流仅做静态检查，Pages 仅手动 workflow_dispatch，本轮不触发它。提交号与最终远端一致性在交付回复记录；CI 运行结果不冒充本地静态结果或部署成功。

## 21. 2026-11-16 客户记忆来源复核

- **FIXED（源码）**：客户记忆原先只验证关联会话及消息角色 `user`。内部会话的员工消息也可使用该角色，不能据此认定是访客输入。新增时现在还要求公开会话和同租户、同会话的访客来源：人工期消息绑定访客会话标识，Agent 消息绑定带访客会话的调用。客户与会话仍只是人工关联，不代表客户登录身份已验证。
- **FIXED（历史与导出）**：旧记录来源无法确认时列表隐藏正文并保留撤回入口；有效且未撤回的此类记录会阻断客户导出预览、生成、发布及已生成文件的下载复核。不会自动修改或删除历史记录；关闭记忆的既有清除操作仍由管理员明确执行。Demo 新访客消息记录模拟来源，旧数据缺少来源时保守隐藏；Demo 不生成真实客户导出。
- **审查范围**：补查企业成员和管理员状态、工作区配置、客服客户/工单、客户记忆与导出、运营统计及相关前端状态；其余未逐项深入的路径仍不能声称全量审查完成。
- **限制**：需要隔离数据库验证查询、并发及旧导出交付；浏览器、运行时和真实模型 NOT_RUN。完整擦除继续 BLOCKED；不绕过 RLS、不操作数据库、不执行测试或构建、不提交推送。

## 22. 2026-11-28 后台任务、检索与客服交付续修

以 `main` 的 `c59906a` 及当前未提交源码为基线。补查了查询 Embedding 和重排、审批执行与 Trace 交付、发布和 Widget 站点、人工接管与草稿、客服工作台选择、客户导出及产品 Worker。第 21 节的客户记忆来源和导出范围校验继续生效。

| 状态 | 问题与修复 | 改动文件 |
| --- | --- | --- |
| FIXED | 查询向量原先只在模型调用后复核索引。网关现在在预留和派发前验证同租户知识库、Agent 当前授权及索引 ID、启用状态、版本、模型和 Endpoint。重排来源由网关在派发事务内绑定。候选失效时丢弃整组重排顺序，现有交付闸门仍复核已绑定依赖。 | `services/model_runtime.py`、`services/vector_index.py`、`services/search.py` |
| FIXED | 审批入口曾用未锁定快照提交过期状态，可能覆盖已消费审批。入口改为只读拒绝，执行预检仍锁行校验。 | `services/approvals.py` |
| FIXED | 人工回复公开会话现在校验 Widget 站点启用、验证时效和当前版本。Bootstrap 等待并发锁后重查站点和断言有效期，重复 nonce 返回明确冲突。 | `services/operations.py`、`services/widget_identity.py` |
| FIXED | 导出写入与清理使用同一任务行锁。写入和发布验证当前构建租约，旧任务不能覆盖新的状态，清理回执也校验自己的租约 token。未过期任务容量检查跨请求键串行，过期申请不会再进入构建。 | `services/customer_exports.py` |
| FIXED | 一个产品任务异常原先会跳过本轮之后的队列。Worker 对各任务使用独立会话并分别处理异常，`--once` 仍报告批次失败。 | `worker.py` |
| FIXED | 通知、深链和保存的旧响应可能覆盖新选择。工作台按选择代次应用响应。记忆操作只更新仍选中的客户，且响应版本须不低于当前详情。 | `frontend/src/features/desk/index.tsx` |

**PASS（静态）**：Ruff 与格式、130 个 Python 3.11 AST、TypeScript `tsc --noEmit`、`git diff --check`。清空进程环境并使用占位 URL 生成 20 个迁移的离线 SQL，核对迁移 head、37 张表的 ENABLE/FORCE RLS 和租户策略，以及 ORM 外键唯一目标。44 张 ORM 表及 48 个索引通过 PostgreSQL 方言编译。无迁移或依赖变更。

**NOT_RUN**：并发审批、Widget 撤权、导出与清理竞争、实际 RLS、检索质量、浏览器、真实模型及性能测量。导出写盘持任务行锁，实际存储延迟与竞争仍需隔离验收。模型预检提交到网络派发之间仍存在异步撤权窗口。其他模块的历史审查结果保持其原证据范围。完整擦除、S3 全版本及备份清理继续 **BLOCKED**。本轮没有运行测试、构建、服务、数据库、提交或推送。

## 23. 2026-11-28 模型结算、文档版本与附件交付

以 `c59906a` 和第 22 节留在工作区的修改为基线。补查 Provider 用量解析、Token 与金额预留/结算、知识管理的正式 API、React、旧版网页及 Demo、附件下载和两种存储后端。

| 状态 | 问题与修复 | 改动文件 |
| --- | --- | --- |
| FIXED | Embedding 解析失败时可能把尚未验证的 `prompt_tokens` 带进结算。统一验证 Chat 和 Embedding 用量，保留已验证的部分，缺失或无效输入用量保持未知。 | `providers.py` |
| FIXED | 金额超额停用预算时同步推进策略版本，旧表单不能覆盖停用状态。React 收到版本冲突后刷新策略与账本。付费派发按 UTC 比较调用日，提交预留后在调用前再检查跨日和价格有效期，明确零次派发沿现有规则释放预留。 | `services/budgets.py`、`services/limits.py`、`services/model_runtime.py`、`frontend/src/adapters/errors.ts`、`frontend/src/features/admin/SecurityControls.tsx` |
| FIXED | 重新处理文档现在绑定管理员看到的代次与更新时间，并在文档锁内校验。React、旧版网页和 Demo 已同步。React 区分文档、分块和索引版本冲突并刷新相应数据。分块变更后同时刷新文档发布状态，分块列表仅显示当前选中文档和指定代次的数据。旧版网页只提供删除影响预览。 | `api/knowledge.py`、`rag_schemas.py`、`services/knowledge.py`、`web/configuration.js`、`frontend/src/adapters/demo.ts`、`frontend/src/features/knowledge/` |
| FIXED | 附件在读取存储后、返回文件前再次核对会话归属。本地与 S3 对象写入统一使用 5 MiB 上限并拒绝空对象，导出分片仍为 4 MiB。 | `services/attachments.py`、`storage.py`、`s3_storage.py` |

**API 兼容性**：外部客户端调用 `POST /documents/{document_id}/reprocess` 时须发送 `expected_generation` 和 `expected_updated_at`，取值来自读取到的 `DocumentOut`。未成功解析过的文档可使用代次 `0`。版本变化返回 `409 document_changed`，需刷新后重新确认。文档上传和发布的请求契约保持原样。

**PASS（静态）**：Ruff 与格式、130 个 Python 文件的 3.11 AST、文档请求 JSON Schema 和路由绑定、TypeScript `tsc --noEmit`、旧版 JavaScript `node --check`、`git diff --check`。本轮无 ORM、迁移、RLS 或依赖变更，沿用第 22 节已记录的离线迁移检查。

**NOT_RUN**：实际并发和授权撤回、隔离数据库、真实供应商结算、S3 读写、浏览器和性能测量。完整擦除及 S3 全版本、备份清理继续 **BLOCKED**。未执行测试、构建或服务启动，未提交或推送。

## 24. 2026-11-28 模型用量结算与 SSE 重连

以 `c59906a` 和第 23 节留在工作区的修改为基线。审查链路覆盖 Provider 用量解析、逐步预留、模型调用累计列和账本、正式 SSE、React 与旧版客服/访客页面，以及 Demo 的访客幂等重放。

| 状态 | 问题与修复 | 改动文件 |
| --- | --- | --- |
| FIXED | 多步累计 Token 可能超过 PostgreSQL INTEGER，单步超额估算可能超过 NUMERIC(24,12)，导致结算事务回滚。0021 扩展累计和占用 Token 列为 BIGINT、账本占用/结算金额列为 NUMERIC(25,12)。金额继续按 12 位小数向上取整，策略限额沿用原口径。 | `models.py`、`db.py`、`migrations/versions/0021_accounting_precision.py`、`services/costs.py`、`services/budgets.py` |
| FIXED | 非法输入用量曾阻止保留独立有效的输出用量。解析保留两侧中可验证的一侧。部分用量继续计入占用，已知一侧超过审核上限时写入 OVERRUN，立即停用付费策略并推进版本。缺失用量继续标为未知，明确零派发可释放预留。 | `providers.py`、`services/budgets.py`、`services/limits.py` |
| FIXED | SSE 原先直接发送排队的阶段和心跳，部分失败帧也没有重新核对权限。发送前重查员工或访客的当前访问权，最终答复继续逐段核对来源。已持久化的失败只发送状态和标识，清理临时预览，进度队列写满时丢弃进度提示。 | `streaming.py`、`stream_events.py`、`frontend/src/adapters/{api,sse}.ts`、`web/{api,stream}.js` |
| FIXED | 断线后原请求键曾在客服处理模式变化时被替换，已确认失败也可能一直重放旧失败。待确认发送绑定原模式和 Agent。确定失败保留草稿并允许再次明确发送；结果未知继续使用原键核对。网络恢复只触发读取。客服/访客状态按版本拒绝过期响应，旧页面闭会后继续低频同步，Demo 人工期重放先检查已有回执。 | `api/public_delivery.py`、`frontend/src/features/{chat,visitor}/`、`frontend/src/adapters/demo.ts`、`web/{chat,public}.js` |

**升级与兼容性**：0021 需要单独授权，未应用。数据库启动闸门要求精确 head，旧列值可无损扩大，迁移可能持有表锁并重写数据。消息 GET 新增 `X-Conversation-Version` 响应头。已经存在且仅含摘要和键的旧客服草稿，可在仍能重建原输入时复用；缺失的原 Agent 标识无法靠摘要恢复。

**PASS（静态）**：Ruff 与格式、131 个 Python 3.11 AST、用量与金额 Schema、TypeScript `tsc --noEmit`、旧版 JavaScript `node --check`、`git diff --check`。使用占位 URL 生成 21 个迁移的离线 SQL，核对 0021 列类型、37 张表的 RLS 声明，以及 44 张 ORM 表、48 个索引和外键目标。无新增依赖。

**NOT_RUN**：隔离数据库中的迁移锁、RLS 和并发，真实供应商费用，浏览器断线恢复及撤权时序。SSE 的权限复核在每次发送前完成，已经交给传输层的帧无法撤回。数据库验收、完整擦除及 S3 全版本和备份清理继续 **BLOCKED**。本轮未运行测试、构建或服务，未提交或推送。

## 25. 2026-11-28 结算与断线并发复核

| 状态 | 发现与处理 | 涉及路径 |
| --- | --- | --- |
| FIXED | 已提交的预留原先可能在另一请求结算超额或管理员停用策略后继续派发。付费请求提交占用后再以租户预算锁核对策略版本和价格目录，并复核调用上下文、凭证、来源与索引租约。等待消耗执行预算，跨 UTC 日或价格过期返回零派发，释放该步骤的预留。各级限额使用同一 UTC 时间快照。 | `services/{budgets,limits,model_runtime}.py` |
| PASS（源码） | 部分用量的已知侧可单独触发 `OVERRUN`。金额保留预留和已知费用的较大值，停用策略时推进版本。未知量保留跨日占用。已有完整用量按原 UTC 窗口和冻结价格结算。0021 只扩大三列 Token 和一列账本金额，可表示旧值及当前模型用量上界，未改动历史迁移和 RLS 声明。 | `providers.py`、`services/{budgets,costs,limits}.py`、`models.py`、`migrations/versions/0021_accounting_precision.py` |
| FIXED | 同会话同键重放统一验证租户、员工或访客会话、操作类型和输入摘要。旧 RAG 重放在锁内重新核对过期状态，避免覆盖并发结算。SSE 内部只接收调用标识或人工消息回执，运行中只返回待确认标识，终态再核对身份、来源和工具交付。访客阶段、心跳与终态都经过同一交付闸门。会话写入按会话锁先于调用锁的顺序处理，交付读取配置使用共享锁。 | `streaming.py`、`services/{agent_turns,chat,conversations,public_delivery,resources,search,tool_execution}.py` |
| FIXED | AI 回答和工具消息在取得会话锁后使用数据库写入时间，避免等待锁的事务起始时间落到已读游标之前。React 和旧版客服及访客页面断线恢复后沿原游标补齐，满页继续取，分页和会话切换使旧响应失效。运行中或发现新 AI 消息时刷新相关运行记录。Demo 回填只合并本次核对的消息标识，避免超过 100 条后把未查询的旧消息误标为来源失效。 | 消息写入服务、`frontend/src/features/{chat/ChatPage,visitor/VisitorPage}.tsx`、`web/{chat,public}.js` |

**PASS（静态）**：Ruff 与格式、131 个 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript `node --check`、`git diff --check`。隔离空环境执行 Alembic 离线 SQL，核对 21 个迁移和 0020→0021 的四列变更。通过 PostgreSQL 方言编译核对 44 张表、48 个索引、147 个外键及 37 张表的 RLS 声明。

**NOT_RUN**：迁移执行、锁等待及运行角色权限、真实账单、SSE 与浏览器并发。付费复核事务提交至实际网络送出仍存在时间窗口，帧进入网络缓冲后无法撤回。增量补齐不会主动复查已展示的全部正式历史，重新读取时仍由服务端检查来源。消息游标使用数据库时间和消息 ID，异常时钟回拨下的排序仍需运行验收。数据库验收、完整擦除及 S3 全版本和备份清理继续 **BLOCKED**。本轮没有运行测试、构建或服务，未调用模型，未提交或推送。

## 26. 2026-11-28 正式历史复核与付费派发窗口

| 状态 | 发现与处理 |
| --- | --- |
| FIXED | 正式环境原先重连只补新消息。React 和旧版员工、访客界面现在先隐藏已展示正文、引用和工具结果，以每批最多 100 个 ID 向原授权路径复核当前页面的全部消息，再沿原游标增量同步。员工端同时重查打开的来源消息。批次失败时继续隐藏缓存并允许重试，权限失效清空交付。分页、再次重连和会话切换使旧批次失效。 |
| FIXED | 员工消息读取和单条来源入口在当前账号及租户授权锁下复核。访客批次沿用发布、站点、会话及公开消息过滤。接口在完成读取后再检查会话有效性。历史记录缺少调用或草稿关联、引用结构不合法、消息引用与已核对调用记录不一致时，逐条脱敏。旧引用本身的文件名、章节标题、摘录和文档对应关系也接受复核。人工消息的自定义元数据不能充当引用。 |
| FIXED | 游标不可用时，客户端复查当前页并优先沿最后一条仍可交付的消息补齐。当前页没有可用锚点时重新读取最新窗口。React 分页加载时隐藏上一页，访客页面可重试失败的目标页。旧版员工页取消被后续分页替代的读请求，只在成功后切换页码。旧版访客结束或重开会话时立即清除旧消息、运行状态、评价和分页位置。 |
| FIXED | 最后一次付费复核原先早于 Provider 封装及子进程启动。现改为在席位获取和封装完成后验证调用、步骤与账本预留绑定，以及当前策略、凭证、来源、已封装的工具定义及授权。子进程同时在进入 HTTP 传输前、完成 DNS 和 TLS 后且第一次写 HTTP 数据前复核最早截止点，涵盖 UTC 日界、价格到期或预定替换、会话／站点有效期、调用／索引租约和执行预算。已知零派发释放该步预留，已结算步骤免受旧回调覆盖。 |

**兼容性**：原消息列表及游标请求仍可使用，新增按 ID 读取。消息游标不可用返回 `409 history_cursor_unavailable`。没有新增迁移、依赖或数据库权限。第 25 节保留当时的证据。

**PASS（静态）**：Ruff 与格式检查、131 个 Python 文件按 3.11 语法解析、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 模块的语法及链接检查、两个消息 GET 的 OpenAPI 契约、`git diff --check`。无连接生成 21 个迁移的离线 SQL，核对 37 张表的 ENABLE/FORCE RLS 声明，并编译 44 张表、48 个索引及核对 147 个外键和工具授权共享锁的 PostgreSQL SQL。

**验收边界**：每批按服务器当前权限取值，批次之间仍可能发生权限变化。数据库授权与外部传输之间仍可能发生异步撤权，已送出的内容无法撤回。浏览器断线、并发撤权、数据库行为和真实模型费用 **NOT_RUN**。数据库验收、完整擦除、S3 全版本和备份清理 **BLOCKED**。

## 27. 2026-11-28 历史上下文、后台任务与 CI 续修

以 `main` 的 `c59906a` 和现有工作区为基线。Terra 并行复核正式消息重连、付费派发与费用、导出和向量后台任务、部署与 CI 源码。

| 状态 | 发现与处理 | 涉及文件 |
| --- | --- | --- |
| FIXED | 历史用户消息含可识别凭证时，原正文及该轮回答曾一起进入后续上下文。RAG 和 Agent 现在跳过整轮，有独立敏感内容的旧回答也不再复用。`conversation_history` 在截取前检查完整正文，并重新复核旧工具快照。摘要解析验证单条来源 UUID 和条目结构，仅保留现有摘要字段及可回到原消息的摘录。 | `services/{chat,agent_turns,tool_connectors,memory}.py` |
| FIXED | 向量索引、草稿和检索诊断收尾可能覆盖并发回收后的调用终态。成功路径锁定调用并核对状态及租约，失败路径只终结仍在运行的调用，保留已有用量和结算。草稿绑定调用和发布前还会锁定草稿，检查当前版本、上下文和生成租约。租约过期保留可重新请求的草稿状态。 | `services/{background,vector_index,drafts,search}.py` |
| FIXED | 导出构建曾可能在清理取得任务后补写分片清单。清单登记在同一任务行锁下检查有效状态、租约和截止时间，提交清单后才写入对象。清理与登记在可重复读事务中发生冲突时，旧构建停止。 | `services/customer_exports.py` |
| FIXED | CI 空白检查曾只比较检出的工作区。PR 使用 base SHA，push 使用事件的 `before`，手动运行比较 HEAD 的第一父提交。首次 push 或手动检查根提交时使用空树。基准不可用时显式失败。 | `.github/workflows/ci.yml` |
| PASS（源码） | 复查 React 和旧版正式历史重连、分页、过期响应、Provider 入口及结算，未确认需要追加修复的缺陷。Docker、Compose、Nginx 和打包入口完成对应源码核对。 | 前端、网关和部署配置 |

**静态证据**：Ruff 与格式检查、131 个 Python 文件的 3.11 AST、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 模块的语法和链接、CI YAML 与脚本语法、55 条相关 OpenAPI 路径、`git diff --check` 均 PASS。Alembic 生成 21 个迁移的离线 SQL，核对 37 张表的 FORCE RLS 声明、44 张表、48 个索引和 147 个外键。无新增依赖、迁移或权限。

**验收边界**：凭证识别沿用现有模式，过滤仅作用于历史复用和相关工具快照。调用是否外发为未知时，个人记忆最近使用时间可能低估，仍缺少独立的未知外发审计语义。CI 比较最终树变更，实际 Actions 运行 **NOT_RUN**。数据库事务竞争、真实模型、浏览器和部署 **NOT_RUN**。数据库验收和无法证明安全的删除继续 **BLOCKED**。未提交或推送。

## 28. 2026-11-28 后台租约、来源兼容与 Trace 授权复核

以 `c59906a` 与第 27 节留在工作区的成果为基线。Terra 分别复核客户导出、向量索引、草稿派发及 Trace。所有结果均为源码与静态证据。

### 后台任务租约与发布

| 状态 | 发现与修复 | 文件 |
| --- | --- | --- |
| FIXED | 导出分片登记、写入和清理由同一任务行锁协调。清理重取任务锁后复查令牌与租约，每片开始前检查截止点。达到截止点时保留未处理及失败的分片，已确认移除的分片不重复处理。只在当前租约内确认无剩余分片后标记删除完成。S3 无法证明的版本清理仍阻断。 | `services/customer_exports.py` |
| FIXED | 导出发布和下载曾在耗时的消息复核前读取范围与到期时间。现在复用确认范围中的会话列表，复核原始可导出正文，再验证范围、请求人授权及任务时效。之前生成的缓存归档也采用当前已知凭证规则核对消息。 | `services/customer_exports.py` |
| FIXED | 缺块查询或模型预留等待可能耗尽向量租约。进入 READY 或提交待派发调用前再次复核。知识编辑会保留 FAILED，管理员可通过现有入口明确重排，旧任务不会因更新内容自动重做未知的付费请求。 | `services/vector_index.py` |
| FIXED | 草稿在领取后变更、拒绝或到期时，旧任务此前仍可能派发 Embedding、重排或生成请求。网关按授权、会话、调用和草稿的顺序复核持久关联、原认证会话、版本、当前上下文与租约。最早截止点进入付费传输闸门。草稿上下文只读取此前允许的用户文本和人工答复，排除草稿派生消息，并减少历史交付的工具、知识锁。终态调用收到迟到的预检拒绝时保留原步骤及用量。 | `services/{drafts,search,model_runtime}.py` |

### 历史上下文、旧摘要与 Trace

| 状态 | 发现与修复 | 文件 |
| --- | --- | --- |
| FIXED | 共享凭证筛查补充带引号的键、应用会话 Cookie、Basic 与 Visitor 授权头。RAG 与 Agent 在敏感、失败或缺失回合处截断此前历史，避免追问跨越缺口绑定旧问题。旧摘要仍读取旧版数组，以真实用户消息核对摘录，去重展开后相同的段落。旧工具快照按当前输出 Schema 和引用形状复核，异常记录走已失效响应。 | `services/{memory,chat,agent_turns,tool_execution}.py` |
| FIXED | Trace 原先按请求初始角色判定能否读取他人调用。现在以授权锁内重新读取的角色判断所有者与管理员权限，读取完成后重查会话时效。 | `api/conversations.py` |

**兼容性**：有效旧摘要的数组契约保留。缺少派发绑定的旧在途草稿调用保守拒绝。旧草稿的来源标记异常或原有上下文包含本轮新识别的凭证时，摘要可能失效，需重新确认草稿。无新增迁移、依赖或数据库权限。

**静态检查**：Ruff 与格式、131 个 Python 3.11 AST 和凭证正则编译、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 模块语法与链接、55 个相关 OpenAPI 路由、21 个迁移的 Alembic 离线 SQL、37 张表的 FORCE RLS 声明、44 张表和 48 个索引的 PostgreSQL 方言编译、147 个外键声明、`git diff --check` 均 PASS。

**NOT_RUN / BLOCKED**：数据库与存储实际并发、真实模型、浏览器均 NOT_RUN。数据库验收、完整擦除、S3 全版本及备份清理继续 BLOCKED。外部操作开始后仍可能跨过截止时间，已发送的响应无法撤回。归档复核覆盖当前可导出消息的已知凭证模式，仍无法证明全量内容敏感识别。未提交或推送。

## 29. 2026-11-29 导出续跑、下载撤权与后台调用回收

以 `main` 的 `c59906a` 和第 28 节留在工作区的成果为基线。Terra 并行复核导出、草稿、向量索引与下载客户端，结合当前源码核对事务边界和终态。

### 导出清理与下载

| 状态 | 发现与处理 | 涉及文件 |
| --- | --- | --- |
| FIXED | 清理原先只有长批次结束才保存进度，崩溃会重复整个未提交批次，失败项也可能长期抢占前部处理机会。每批限制为 16 片，在同一任务行锁下持久化未完成清单，失败项移至尾部并保留退避，无法解析的旧分片仍留在清单中。提交前中断时，本地存储按已登记的键幂等重试。 | `services/customer_exports.py` |
| FIXED | 已打开的下载原先可以在初次复核后继续传输。发送前完整复核范围和来源，并持有临时文件直到下载授权审计提交。传输中每 4 MiB 独立复核会话、管理员身份、申请人、任务状态和时效，失败中断响应。响应完成、断开或异常时关闭临时文件。React 切换客户时取消旧下载，拒绝保存空文件或长度不符的文件。授权审计记录下载获准，实际完成待运行验证。 | `services/customer_exports.py`、`api/product_capabilities.py`、`frontend/src/features/desk/CustomerExports.tsx` |
| FIXED | 可导出附件的文件名曾直接进入归档清单，旧缓存也可能继续交付含已知凭证模式的名称。范围复核现在筛查可导出附件的原文件名，覆盖申请、生成、发布和下载，保留原范围摘要结构。 | `services/customer_exports.py` |

### 草稿、向量索引与管理员运行记录

| 状态 | 发现与处理 | 涉及文件 |
| --- | --- | --- |
| FIXED | 草稿重新生成曾沿用旧调用关联，旧来源或配置失效会让新任务提前失效。重新生成清除当前关联和旧交付字段，旧调用与账本保留。草稿任务到期时标记 EXPIRED，单独的租约过期且草稿仍有效时回到可显式重试的 DRAFT。发布在锁内再次核对原会话和当前调用绑定及租约。 | `services/drafts.py` |
| FIXED | 索引在找不到缺块时曾可能以失效的 Agent 配置或会话进入 READY。领取后核对 Agent 启用、供应商、URL 与知识授权，等锁后复核发布会话及索引、模型调用租约。 | `services/vector_index.py` |
| FIXED | Worker 中断可能留下已过期但仍显示 running 的后台调用。草稿和索引把新调用租约收紧至任务截止时间。产品 Worker 每轮最多回收 32 条本租户已过期的草稿、索引和检索调用，跳过已锁的调用。回收写入未知终态，保留步骤和预算预留。迟到的回执仍可结算匹配步骤，发布须通过当前运行态检查。 | `services/background.py`、`services/{drafts,vector_index,search}.py`、`worker.py` |
| FIXED | 管理端模型调用列表、详情和成本接口曾依赖请求开始时的管理员角色。读取及回收现在位于共享授权门内，并在返回前复核会话和当前角色。 | `api/model_access.py` |

**兼容性与静态检查**。ZIP 返回原地址和媒体类型，新增 `Content-Length` 及对应 OpenAPI 声明。旧导出保留原范围摘要结构，仍需通过当前的来源及文件名检查。无新增迁移、依赖或数据库权限。Ruff 与格式检查（173 项）、131 个 Python 3.11 AST、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 模块语法及链接、77 条 OpenAPI 路由声明、21 个 Alembic 离线迁移、37 张表的 ENABLE/FORCE RLS 声明、44 张表及 48 个索引的 PostgreSQL 方言编译、147 个外键目标与 `git diff --check` 均 PASS。

**验收边界**。传输中的检查覆盖会话、身份及任务时效，来源和范围完整复核位于传输前。单片授权确认到发送仍有时间窗口，已交给传输层的字节无法撤回。清理检查点提交前中断仍需重试该批。数据库实际并发、存储恢复、代理中断、浏览器及真实模型均 NOT_RUN。数据库验收、完整擦除、S3 全版本和备份清理继续 BLOCKED。未提交或推送。

## 30. 2026-11-30 导出逐片验源、清理续跑与迟到结算

以 `main` 的 `c59906a` 和第 29 节所在的工作区为基线。Terra 独立复核清理、下载、草稿和索引租约、结算及相邻授权入口，源码改动按当前工作区增量记录。

### 导出清理断点续跑

- **PASS（源码调用链）**。领取事务提交令牌和租约后，清理用同一任务行锁重新核对所有权和时间。每批最多 16 片，提交时只留下未处理和失败分片。失败片移到队尾并退避，本地已不存在的登记目标与临时文件可幂等重试。批次提交前中断仍会重试该批。单次存储操作可能跨过截止时间，后继领取在行锁释放后才能继续。
- **BLOCKED**。S3 删除会保留待清理分片，以 `CLEANUP_BLOCKED` 记录失败。完整物理擦除、版本、副本和备份仍需授权与完整性证明。

### 下载过程中撤权与来源撤回

- **P1 / FIXED**。原下载流逐片检查了管理员会话和任务，在网络交付期间仍可沿用开始前的知识及客户来源复核。本轮在每片发送前开启独立 RLS 事务，复核申请人、任务状态与有效期、确认范围、附件及随 ZIP 导出的模型或草稿消息来源。历史来源沿用实时消息的知识、工具和个人记忆交付检查。分页使用消息游标并受快照数量约束，后续分片只按已绑定 ID 校验有动态来源的消息及其正文摘要。当前客户资料、记忆授权、会话关联或附件与确认范围不一致时中断流。事务在交付分片前结束。
- **P1 / FIXED**。归档校验同时比较实际 ZIP 内的唯一清单和持久清单。附件逐项匹配当前会话归属、可导出状态、名称、大小和摘要，旧归档可沿用 v1 范围摘要。请求列表、详情和申请幂等重放的 `manifest` 保留对象类型，已有效归档只返回 `file_count` 与 `attachment_count`，完整清单及名称经授权 ZIP 交付。
- **NOT_RUN**。逐片复核会额外读取授权和来源数据，实际事务耗时、吞吐、代理中断及客户端截断检测待隔离验收。分片复核完成至发送之间仍有时间窗口，已经交给传输层的字节无法撤回。凭证筛查覆盖既有模式。

### 草稿、向量索引与迟到结算

- **PASS（源码调用链）**。过期调用回收只终结 `ModelCall`，保留原运行步骤和费用预留。迟到回执须在调用行锁下匹配步骤下标、预留 ID 和运行状态，且账本只对 `RESERVED` 行结算。回执可写入原步骤的用量，不会重开调用。草稿同时检查调用运行态、版本、上下文摘要、关联和截止时间，索引检查调用运行态、版本、令牌和截止时间。工作项已回收或重新领取时，旧发布和旧失败处理均受原绑定约束。未知或部分用量继续占用对应预算，真实账单与数据库竞争均 NOT_RUN。
- **P1 / FIXED**。草稿发送后，误发的生成、编辑或拒绝请求曾能在校验状态前提交 `EXPIRED`。终态校验现在先于上下文过期处理。历史及草稿上下文以持久 `sent_message_id` 识别派生消息，包括处于异常状态的旧草稿。发送时在新消息写入事务内绑定来源，有相同请求键的普通消息因来源不同而触发幂等冲突。

### 相邻权限与变更范围

- **P1 / FIXED**。会话摘要可返回经过来源筛查的原文摘录，本轮在读取前取得共享授权门，交付前再次检查当前会话和成员。
- 本轮涉及 `services/customer_exports.py`、`services/{conversations,drafts}.py`、`api/{product_capabilities,conversations}.py`、`product_schemas.py`、本报告及 `DEPLOYMENT.md`。原有 0021 与其他迁移、依赖及 RLS 声明沿用。

### 静态证据和验收边界

- **PASS**。Ruff 和 173 个文件的格式检查、131 个 Python 3.11 AST、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 的语法及静态资源检查、77 条 OpenAPI 方法声明。OpenAPI 核对了 ZIP 二进制响应与长度字段、任务清单统计和摘要接口。
- **PASS**。21 个 Alembic 迁移的离线 SQL、37 张表的 ENABLE/FORCE RLS 与租户策略声明、44 张表和 48 个索引的 PostgreSQL 编译、147 个外键目标，以及附件关联与下载任务锁的 SQL 声明。
- **PASS**。`git diff --check`、`git diff --cached --check` 和 17 个相对 Markdown 链接。本轮增量涉及 8 个路径，其他 62 个已有修改路径的散列与初始基线一致。HEAD 和暂存区一致。
- **BLOCKED / NOT_RUN**。数据库验收、完整物理擦除及 S3 全版本、副本和备份清理继续 BLOCKED。真实并发、Worker 中断恢复、传输、浏览器、存储与模型均 NOT_RUN。未运行测试、构建或服务，未执行迁移、提交或推送。

## 31. 2026-11-30 历史交付和导出授权复核锁顺序

基线为 `main` 的 `c59906a` 和第 30 节后的工作区。Terra 独立检查了历史、工具及模型入口、跨会话导出事务和运行记录权限。

### 历史消息、工单与人工接管

- **P1 / FIXED**。历史交付先锁 Agent 配置，再经旧的人工接管收据获取会话写锁。聊天和草稿生成先锁会话，再等待 Agent 配置，形成反向等待。历史读取先取会话共享锁，交接状态、工单版本和个人记忆同意的纯读取校验也使用共享锁。现有写入路径使用写锁。Agent 派发和检索收尾先锁会话再锁调用，SSE 终态和直接工具结果采用相同的会话优先顺序。
- **P1 / FIXED**。继承的工具记录只能从同一企业及会话解析，历史复核同时锁定其 Agent 配置和工具定义。反馈关联来源的复核沿用共享锁，避免把历史读取时的 Agent 锁升级为写锁。人工接管资料包保留来源检查，交付前重查员工会话。
- **P1 / FIXED**。公开草稿发送先查看草稿来源、再等待发布记录，而发布更新先锁发布记录、再等待 Agent 配置。发送现在先取得访客、发布和站点授权再审核草稿来源。草稿批量复核遇到正在更新的配置、知识或凭证时终止当次读取，草稿读取和处理在锁后重查会话。
- **P1 / FIXED**。访客附件上传在登记与就绪两个阶段均先取得会话写锁。附件下载的最终会话及附件校验均用共享锁，并在交付前复核会话。这样可避免两次上传或下载分别持有共享锁后竞争升级。存储 I/O 保留原有的事务边界。

### 导出分片与跨会话并发

- **P1 / FIXED**。之前跨页复核可能先持有知识库 K 的共享锁，再等待后续消息引用的 Agent B，恰好和 Agent B 知识授权写入的顺序相反。历史分页和导出对会话、配置、工具、工单、记忆与知识依赖使用 `FOR SHARE NOWAIT`。行锁争用及可重复读的并发更新冲突中止本次复核。HTTP 交付前返回 `409 source_review_busy`，已开始的流中断，Worker 发生冲突按当前租约的失败路径收尾。确认失权仍走原有遮蔽或拒绝流程。[PostgreSQL 行锁子句](https://www.postgresql.org/docs/15/sql-select.html#SQL-FOR-UPDATE-SHARE)
- **P1 / FIXED**。归档构建保留外层 `REPEATABLE READ` 快照。每页在 SAVEPOINT 内完成复核并物化消息，回滚该 SAVEPOINT 后才压缩本页或进入下一页。这样构建过程不会把各页的来源行锁累积到压缩和存储读取阶段。发布与下载仍在新事务复核。每个 4 MiB 下载分片取得任务共享锁，复核当前来源和范围后提交事务，再交给传输层。[PostgreSQL 锁与 SAVEPOINT](https://www.postgresql.org/docs/15/explicit-locking.html)
- 审核既有归档时，客户行共享锁与手动修改客户记忆和撤回同意的写锁协调。后台到期清理和自然到期仍由当前范围复核检出。逐片复核仍有数据库开销，提交至发送之间有时间窗口，已经交给传输层的内容无法撤回。NOWAIT 约束行锁等待，数据库表锁和真实延迟待隔离验收。

### 运行诊断和其他遗留项

- **P1 / FIXED**。会话运行列表和详情原先仅按企业及会话查找，普通成员能够查询其他人的诊断数据并触发回收。列表、详情和 Trace 现统一限制为员工本人或当前管理员。访客调用记录中的发布者 ID 是数据库关联，只有管理员可用员工端诊断入口读取这些调用。列表先按权限过滤再分页，回收只处理已授权记录，交付前再复核身份。
- **P1 / FIXED**。管理员工具运行列表及详情现在使用当前管理员授权门和交付前复核。多个调用或工具执行的到期回收按 ID 取锁，返回列表仍按原分页排序。
- 本轮增量覆盖历史消息、来源和工具验证，导出、草稿及附件事务，Agent 派发、SSE 和运行诊断接口，React 与旧版页面错误说明，以及本报告与部署文档。原迁移、Schema、RLS、数据库角色及依赖未改。未确认新增 P0。

### 静态证据和验收边界

- **PASS**。Ruff 与 173 个文件的格式检查、131 个 Python 3.11 AST、TypeScript `tsc --noEmit`、15 个旧版 JavaScript 模块的语法与静态链接检查，以及 100 条 OpenAPI 操作声明中的 10 个目标接口。
- **PASS**。13 条 PostgreSQL 共享 NOWAIT 查询声明的方言编译，历史与导出锁处理、SAVEPOINT 和分片事务边界的 AST 检查。21 个迁移生成离线 SQL，核对 37 张表的 ENABLE/FORCE RLS 与租户策略声明，编译 44 张表和 48 个索引，并核对 147 个外键目标。Git 差异和暂存区空白检查通过。
- **PASS**。17 个相对文档链接。本轮增量涉及 26 个路径，其余 51 个既有修改路径的字节散列与基线一致。HEAD 保持 `c59906a`，暂存区为空。
- **NOT_RUN**。真实锁等待和死锁时序、撤权并发、Worker 租约、分片截断与重试、浏览器、存储、真实模型均未运行验收。模型语义评估和供应商账单对账仍待实际证据。未运行测试、构建或服务，未执行迁移、提交或推送。
- **BLOCKED**。数据库验收、完整物理擦除、S3 全版本、副本和备份清理仍受既定限制。

## 32. 2026-11-30 历史与导出分片的撤权和到期复核

基线为 `main` 的 `c59906a` 及第 31 节后的 77 个未提交路径。Terra 独立复核了历史和导出的锁顺序、到期时间传递及相邻接口调用。

### 历史消息与工单

- **P1 / FIXED**。工单工具查询复核后，直接更新工单的路径仍可提交状态变化。已关联工单的创建和更新统一先锁会话，更新再锁工单。历史复核持会话共享锁并刷新工单查询结果，覆盖空结果、新增工单和排序变化。客户查询额外锁定同租户客户记录，与客户资料更新协调。源码中的已知行锁冲突会中止历史复核并返回 `source_review_busy`。
- **P1 / FIXED**。个人记忆逐条复核通过后，可能在同页后续来源查询期间自然到期。历史在整页来源校验后遮蔽已经到期的关联消息，员工分页、按 ID 批量读取及单条来源接口均在最终会话检查后再核对最早到期时间。RAG 重放、Agent 输出和交接来源也使用该时限。访客历史的会话、访客凭证和 Agent 配置初次交付锁使用 NOWAIT，响应前检查访客授权。

### 导出分页保存点与分片

- **P1 / FIXED**。构建仍在 `REPEATABLE READ` 中按页物化消息并回滚 SAVEPOINT。生成的文件在发布前进入新事务复核。发布、下载预检及每个分片的当前范围复核使用 NOWAIT 共享锁保护客户、全部关联会话、工单和客户记忆。没有消息的会话也纳入锁定范围。附件和满意度写入遵守会话写锁，独立工单和后台到期清理分别由工单行与记忆行约束。范围锁保留到复核事务结束，后续逐页检查知识及工具来源期间无需再扫描一遍确认范围。[PostgreSQL 行锁与保存点](https://www.postgresql.org/docs/15/explicit-locking.html)
- **P1 / FIXED**。归档内容按确认集合选择可导出的客户记忆，保留相关个人记忆和客户记忆的最早到期时间。构建、登记、写入及发布前检查到期时间。发送分片前使用当前事务重查授权、范围、消息绑定及来源，事务提交后再比较任务和记忆的有效期。来源撤回、工单范围变化或记忆到期可在后续分片检查时中断流。

### 相邻交付缺口

- **P1 / FIXED**。SSE 的消息回执、运行中和失败结果在物化后检查会话，成功结果经 Agent 输出的最终授权和到期复核。内部回答反馈列表增加员工授权门和最终会话检查，访客状态和满意度交付复核当前访客凭证。满意度并发首次写入通过会话写锁串行化。
- **P1 / FIXED**。客户和个人记忆列表在当前员工授权下协调同意、忘记和到期写入，响应前排除已到期项。模型上下文继续使用有界、按用户和租户筛选的来源查询，并在原派发检查中复核同意、版本和时效。

### 静态证据和验收边界

- **PASS**。Ruff 与 173 个文件的格式检查，131 个 Python 3.11 AST，TypeScript `tsc --noEmit`，15 个旧版 JavaScript 模块的语法、静态链接和 HTML 资源检查。静态 OpenAPI 生成 174 个操作，核对了本轮相关的 11 个接口。
- **PASS**。从源码提取并编译 13 条 PostgreSQL 锁语句，核对页内物化、SAVEPOINT 回滚、事务退出后检查分片时限及记忆内部调用的顺序。21 个迁移生成离线 SQL，核对 37 张表的 ENABLE/FORCE RLS 与租户策略、44 张 ORM 表、48 个索引及 147 个外键唯一目标。迁移、数据库角色、依赖与接口响应 Schema 保持原声明。
- **PASS**。Git 空白检查和基线比对。本轮增量涉及 22 个路径，其余 58 个既有修改路径的内容散列与基线一致，全部既有未提交路径保留，HEAD 与暂存区保持原状态。
- **NOT_RUN**。真实并发撤权、行锁竞争、分页回滚、自然到期、下载截断和客户端重试，以及真实存储、模型和浏览器。事务提交至传输之间仍可能发生权限变化，已经进入传输层的内容无法撤回。数据库表锁及实际复核开销待隔离验收。
- **BLOCKED**。数据库验收、完整物理擦除、S3 全版本、副本和备份清理。未运行测试、构建或服务，未执行迁移、提交或推送。

## 33. 2026-12-09 公开会话交付、草稿发送和导出有效期

以 `main` 的 `c59906a` 与本轮开始时的 91 个未提交路径为基线。三位 Terra 分别复核公开历史、导出交付和后台调用，未发现需要调整迁移、角色或结算协议的新增问题。

### 访客历史与消息写入

- **P1 / FIXED**。历史页已有会话及来源的 NOWAIT 读取，初始访客认证仍可能在发布、发布者、租户、成员或站点行上等待。访客认证入口和历史最终复核沿整条授权链传递 NOWAIT，冲突返回 `source_review_busy` 并回滚请求事务。站点校验后再次比较访客令牌期限。访客上下文遇到非空的员工记忆来源仍拒绝交付。[PostgreSQL 行锁子句](https://www.postgresql.org/docs/15/sql-select.html#SQL-FOR-UPDATE-SHARE)
- **P1 / FIXED**。访客消息、转人工后的同键重放和结束会话曾可能在首次检查后遇到发布所绑定的 Agent 变更。写入先取会话写锁，再核对当前访客、Agent 版本和站点。人工期回执复核适用于 HTTP 与 SSE。结束会话在变更终态前复核有效凭证，拒绝已在另一请求中结束的会话。原有消息键、内容比对、AI 准入和回收终态规则继续生效。
- **P1 / FIXED**。历史分页和回答反馈使用 JSONB 子结构匹配最终回答标记。人工消息允许字符串元数据，旧查询对 `final` 做布尔强制转换，可能使历史查询失败。该查询现在只匹配 JSON 布尔值 `true`，原人工消息继续按消息来源可见。[PostgreSQL JSONB 运算符](https://www.postgresql.org/docs/15/functions-json.html) · [表达式求值规则](https://www.postgresql.org/docs/15/sql-expressions.html#SYNTAX-EXPRESS-EVAL)

### 草稿与文件交付

- **P1 / FIXED**。员工可用另一个 Agent 生成内部草稿。此类草稿原先可以确认发送，随后被公开历史按发布绑定遮蔽。发送先锁定并复核发布、Agent 版本和站点，在创建消息前拒绝不匹配的草稿。界面提示使用入口绑定的 Agent 重新生成并审核。人工直接回复使用相同的发布锁。旧草稿重放复用原消息回执和来源检查。
- **P1 / FIXED**。附件元数据列表的员工路径增加当前授权门，员工及访客列表均在分页物化后复核凭证。

### 导出分片

- **P1 / FIXED**。导出逐片复核取得当前员工会话的真实到期时刻。复核事务结束后至分片交付前检查任务、员工会话及已核定的最早记忆期限。失败沿现有中断路径关闭归档。

### 静态证据和验收边界

- **PASS**。Ruff 全仓检查、174 个文件的格式检查、132 个文件的 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript 语法与静态链接、HTML 资源和发布文件扫描。相关四个 Router 的离线 OpenAPI 生成 56 个操作，核对了 11 个受影响接口。
- **PASS**。编译核对 8 条 PostgreSQL 共享锁表达式和 2 条 JSONB 谓词。静态检查覆盖访客写入授权前置、草稿发送绑定、分页 SAVEPOINT 回滚以及导出事务结束后的截止时间检查。21 个线性迁移的离线 SQL 对应 44 张 ORM 表，37 张表保留 ENABLE/FORCE RLS 与租户策略。
- **PASS**。Git 空白检查与工作区比对。增量涉及 13 个路径，覆盖访客、会话、反馈、附件、草稿、导出和 SSE 源码、前端错误说明及本报告。91 个既有未提交路径全部保留，79 个路径的内容散列与基线一致。HEAD 和暂存区与基线一致。
- **NOT_RUN**。真实数据库锁竞争、迁移、并发撤权、响应和分片截断、浏览器、存储及模型。NOWAIT 复核适用于行锁。事务释放至实际传输仍可能发生授权变化，已进入传输层的内容无法撤回。
- **BLOCKED**。数据库验收、完整物理擦除、S3 全版本、副本和备份清理。本轮遵守仅静态检查边界，未运行测试、构建、服务或发布操作。

## 34. 2026-12-09 公开消息重放、草稿确认与导出发送期限

以 `main` 的 `c59906a` 和本轮开始时的 92 个未提交路径为基线。三位 Terra 分别只读复核访客事务、公开草稿及导出交付，复查了修订后的调用链。

### 公开会话 NOWAIT 与访客回执

- **P1 / FIXED**。公开发送、人工期追加和结束会话原先持发布等授权行锁等待首个会话写锁。首次锁定会话改用 `FOR UPDATE NOWAIT`，随后复核访客、发布版本、站点与 Agent。公开 SSE 在后台线程取件及交付复核时也使用 NOWAIT，冲突沿 `source_review_busy` 返回。访客同键重放继续绑定访客会话及输入，行锁冲突和授权失败不会新增消息。[PostgreSQL 锁子句](https://www.postgresql.org/docs/15/sql-select.html#SQL-FOR-UPDATE-SHARE)
- **P1 / FIXED**。等待模型准入锁或模型阶段收尾时，访客令牌或站点验证可能到期。认证记录两者的较早时间。访客 AI 消息及结束状态在事务内写入后、提交前核对时限。工具执行跨事务返回后重新固定公开入口与 Agent，再写入工具消息。事务失败沿原回滚和调用结算处理。
- **P1 / FIXED**。SSE 在后台授权检查与回执返回事件循环后复核访客时限。终态和后续答复帧仍按当前发布、会话及来源复核。已确认的同键历史操作继续使用原调用或消息标识。

### 公开员工回复与草稿

- **P1 / FIXED**。普通员工回复及已采纳草稿的同键分支原先可能直接返回旧回执。现在先核实回复人当前权限、访客会话、发布、Agent 版本及站点。已采纳草稿复用原记录与现有来源校验。公开发布失效会拒绝回复动作及其重放，员工可通过其有权访问的历史接口核实先前消息。
- **P1 / FIXED**。生成草稿的时限可能在审核来源、落盘或构造响应期间越过。新发送在事务结束前复核草稿及访客、站点时限。失效时回滚本次消息与草稿状态。公开草稿仍要求与入口绑定的 Agent 一致。

### 导出分片有效期

- **P1 / FIXED**。归档重组在读取存储分片前检查任务、认证会话和已核定记忆的期限。逐片事务继续复核当前授权与来源。导出携带的最早期限只会收紧，HTTP 追踪中间件在接收已准备的分片后、交给 ASGI 传输前再次核对。期限失效中断响应并走临时文件关闭路径。客户端保留完整长度校验，传输层已接收的字节无法撤回。[ASGI 响应正文与发送缓冲](https://asgi.readthedocs.io/en/latest/specs/www.html#response-body-send-event)

### 静态证据与验收边界

- **PASS**。Ruff、174 个文件的格式检查、132 个 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript 语法及静态链接、HTML 资源和发布文件检查。四个 Router 的离线 OpenAPI 包含 56 个操作，核对 10 个相关接口及 SSE/ZIP 交付声明。
- **PASS**。编译 PostgreSQL 8 条 NOWAIT 共享锁、4 条 NOWAIT 写锁。按源码核对锁后认证、刷写后截止检查、已发送草稿的重放、SSE 线程交接及外层导出期限。21 个线性迁移离线生成 SQL，核对 44 张 ORM 表与 37 张表的 ENABLE/FORCE RLS 和租户策略。
- **PASS**。比对 92 个已有未提交路径、HEAD 与暂存区。变更覆盖公开会话、Agent、SSE、员工回复与草稿、导出、HTTP 响应中间件及相关文档。
- **NOT_RUN**。数据库锁竞争、事务回滚及提交时序、模型、实际 SSE/下载截断、代理缓冲和浏览器。NOWAIT 覆盖指定行锁，模型准入仍可能等待事务级授权和限额门。最后一次授权核对与提交或传输之间仍存在时间窗口。
- **BLOCKED**。数据库验收、完整物理擦除及 S3 全版本、副本和备份清理。外部副作用恢复和供应商账单对账仍需真实契约与授权。本轮只有静态检查，没有提交或推送。

## 35. 2026-12-09 流式交付、访客签发与草稿重放复核

本轮从 `main` 的 `c59906a` 和 92 个未提交路径继续。Terra 分别复核流式发送和断连、导出来源和期限，以及访客凭证与草稿来源。审查使用本机锁定的 FastAPI、Starlette、AnyIO 和 Uvicorn 源码。

### SSE 与并发撤权

- **P1 / FIXED**。Starlette 的 HTTP 追踪中间件此前可在上一帧等待 ASGI 发送时提前准备下一帧。SSE 现在等上一帧的 `send` 返回，再开始下一帧的授权和来源复核。员工认证会话、访客凭证和站点授权，以及员工回答的关联个人记忆期限在工作线程结束后和实际交给 ASGI 前检查。连接仍可用时，到期帧由无正文的失败帧替代。React 与旧员工端清除预览，记忆期限失效时还会复核已展示历史。
- **PASS（源码）**。回执及终态仍以当前员工或访客身份、会话、调用或消息归属复核。断连监听停止该流的后续处理。已受理的模型任务继续按原幂等键、租约和结算规则收尾。

### 导出分片与断连清理

- **P1 / FIXED**。每个 4 MiB 分片的 ASGI `send` 返回后才审核下一片。每次使用独立事务检查当前申请人、管理员会话、任务、确认范围、附件和消息来源。已确认的任务、会话和记忆期限只收紧，来源逐页复核在到期或收到断连信号后停止继续取页。归档重组的分页和存储分片读取也检查已知期限。
- **P2 / FIXED**。ASGI 2.4 以下沿用 Starlette 的断连监听，2.4 及以上在流响应中主动读取断连信号。停止信号唤醒等待发送确认的响应。同步分片迭代返回后由响应退出路径关闭临时文件，客户端按 `Content-Length` 校验完整 ZIP。正在执行的一条 SQL 或一次存储读取仍需自行返回。实际断连、代理缓冲和资源释放时序待验收。

### 访客签发与草稿重放

- **P1 / FIXED**。Bootstrap 交换及访客会话创建锁定当前发布、Agent 版本及站点。访客会话创建在一个事务内消费授权、建立会话并写审计，刷写后检查 Bootstrap 和站点约束下的访客期限。签发日期限流继续使用原事务级锁键，争用改为直接返回 `source_review_busy`，避免持授权行锁等待限流锁而延迟撤权。
- **P1 / FIXED**。草稿的详情、列表及已采纳的同键回执在来源查询和员工授权复核后再次核对草稿期限。旧发送记录即使缺少消息元数据里的草稿标记，持久 `sent_message_id` 仍阻止从普通消息入口取得同键回执。重放通过原草稿动作和现有来源复核，新发送继续原有确认、消息和草稿事务。
- **P1 / FIXED**。客户、工单、内部备注、会话队列及员工通知等敏感读取补齐当前员工授权门。函数范围的读取依赖会在序列化后、提交与发送前重核身份，资料导出及通知已读操作也检查当前权限和到期状态。

### 静态证据与验收边界

- **PASS**。Ruff 与 175 个文件的格式检查、133 个 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript 语法和模块链接、HTML 资源及 276 个发布文件的静态检查。四个 Router 的离线 OpenAPI 含 73 个操作，核对 16 个相关契约，包含 SSE、ZIP 长度头和员工租户参数。
- **PASS**。PostgreSQL 方言编译核对 7 条 `FOR SHARE NOWAIT` 与 1 条 `FOR UPDATE NOWAIT` 声明。静态顺序检查覆盖访客签发和期限、草稿重放、员工读取、流式发送确认、导出断连与事务退出。离线 SQL 渲染至 `0021_accounting_precision`，检查 21 个线性迁移、44 张 ORM 表、48 个索引及 37 张租户表的 ENABLE/FORCE RLS 与策略。
- **PASS**。Git 空白和暂存区检查。92 个原有未提交路径全部保留，76 个字节散列一致。本轮增量 18 个路径，覆盖 `http_delivery.py`、`main.py`、`streaming.py`、`dependencies.py`、相关 API 和服务、React 与旧工作台，以及本报告、部署和 Widget 文档。HEAD 与暂存区一致。
- **NOT_RUN**。真实锁竞争、撤权时序、迁移、SSE/ZIP 断连和回收、模型、浏览器及运行验收。授权事务提交到 ASGI 发送之间仍有时间窗口，已交给传输层的内容无法撤回。大归档准备阶段的存储读取按已有 I/O 边界完成，主动断连监听覆盖流响应阶段。
- **BLOCKED**。数据库验收、无法证明安全的物理擦除及 S3 全版本、副本和备份清理。本轮仅执行静态检查，未提交或推送。

## 36. 2026-12-09 发送前撤权、导出预检断连与公开接口锁序

从 `main` 的 `c59906a` 和 94 个未提交路径继续。三位 Terra 分别只读复核了流式交付、导出资源和公开状态及评价。框架行为以本机锁定的 FastAPI、Starlette、AnyIO 和 Uvicorn 源码为依据。

### 授权复核与实际发送

- **P1 / FIXED**。上一轮的发送确认只能说明上一帧已被 ASGI 接收。Uvicorn 在高水位时仍可能让下一帧在授权事务结束后等待写缓冲。HTTP 追踪改为直接传递 ASGI 消息，保留请求体上限、30 秒读取预算、CSP、响应头和脱敏日志。每次先发空的非终态事件，利用当前 Uvicorn 的写流控制等待缓冲可用，再复核并生成 SSE 帧或 ZIP 分片。事务在发送正文前结束。
- **P1 / FIXED**。员工会话、访客凭证、站点验证、导出任务和关联记忆沿用已核对的最早期限。实际 `send` 使用剩余有效期作为取消期限。SSE 在发送开始前发现已到期时可以发出只包含错误状态的终态帧。发送等待超时后截断流，避免再次发送可能已被接收的内容。SSE 终态与 ZIP 最后一片在本次发送中关闭正文。

### 导出预检断连与资源所有权

- **P1 / FIXED**。原先在同步路由完成 ZIP 重组后才开始监听断连。下载现由响应任务在独立数据库会话中预检，从预检开始使用同一个 ASGI 接收监听器。当前管理员、任务和范围复核通过且 ZIP 校验完成后才发送成功响应头。头部发出前的业务错误仍由原 API 错误处理器映射。
- **P2 / FIXED**。断连后停止后续范围查询、分页和存储分片处理，并取消挂起的发送。响应子任务独立管理同步迭代、归档和清理。外层请求取消时先发出停止信号，等待已运行的工作线程完成，再由资源所有者关闭迭代器和匿名临时文件。已受理的 SSE 模型任务仍按原键执行。每片仍复核来源及确认范围，客户端按 `Content-Length` 校验完整 ZIP。

### 公开会话状态与评价

- **P1 / FIXED**。公开状态及评价读取原会持有授权共享锁等待会话、访客或 Agent 行，状态回收也可能阻塞于模型调用及工具行锁。三类公开读写复核改用 `NOWAIT`。状态和结束会话的回收按模型调用再工具执行的顺序加锁，争用返回 `409 source_review_busy`，未提交的回收随事务回滚。
- **P1 / FIXED**。评价提交直接获取会话写锁，再固定访客和 Agent 授权。同会话的并发评价及导出范围复核继续通过会话锁协调。状态、评价读取及评价提交在响应序列化后、提交前再次检查访客权限和期限。结束会话先固定会话、访客和 Agent，再回收过期调用，在关闭状态刷写后校验期限。

### 静态证据与验收边界

- **PASS**。Ruff、175 个文件的格式检查、133 个 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript 模块、HTML 资源和 276 个发布文件的静态检查。四个 Router 生成的 OpenAPI 含 73 个操作，核对两个 SSE、ZIP、状态、评价读写和结束会话共 7 个契约，以及 3 个访客接口的函数范围依赖和数据库会话共享。
- **PASS**。编译 8 条 PostgreSQL `NOWAIT` 锁表达式并复核实际调用顺序。离线 SQL 包含 21 个线性迁移，核对 `0021_accounting_precision`、44 张 ORM 表、48 个索引以及 37 张表的 ENABLE/FORCE RLS 和租户策略。
- **PASS**。Git 空白和暂存区检查。本轮增量 12 个路径，94 个既有未提交路径全部保留，其中 82 个字节散列一致。HEAD 和暂存区与基线一致。变更覆盖 `http_delivery.py`、`main.py`、`streaming.py`、导出及公开 API、导出与公开会话服务、调用回收服务，以及本报告、部署和 Widget 集成说明。
- **NOT_RUN**。真实撤权时序、锁竞争、迁移、发送背压、断连、同步线程和临时归档的退出时序、代理、浏览器及模型。空正文等待写容量的依据为本机 Uvicorn 的 HTTP 实现，其他 ASGI 服务器与代理需分别验收。授权事务到发送仍有交接竞态，已接收字节无法撤回。已经发起的 SQL 和存储 I/O 依赖现有超时或返回，硬退出时的清理由运行验收确认。
- **BLOCKED**。数据库验收、无法证明安全的物理擦除及 S3 全版本、副本和备份清理。当前交付为本地源码和文档。

## 37. 2026-12-09 ASGI 中断、导出资源回收与公开接口回滚

从 `main` 的 `c59906a` 和 94 个未提交路径继续。三位 Terra 分别只读复核发送、资源归属和请求事务。

### ASGI 直发、背压与尾帧

- **P1 / FIXED**。生产端提前结束时，通用流响应曾补发空的结束事件，绕开 SSE 终态和 ZIP 最后一片的显式标记。提前耗尽迭代器现在截断响应。发送中超时或断连直接退出，只有明确终态可完成正文。SSE 在开始该次发送前检测到到期时，仍可发送仅含错误状态的终态帧。
- **P2 / FIXED**。单次 ASGI 发送采用 60 秒和授权剩余期限中的较短者，覆盖等待写容量的空事件、响应头和正文。长时间无法完成一次写入的连接会被截断。锁定的 Uvicorn h11 与 httptools 都先等写容量，之后才处理空的非终态事件。已开始的响应发生中断时，两者都关闭未完成的传输。

### 断连后的线程和临时归档

- **P1 / FIXED**。ZIP 预检成功而数据库会话退出报错时，临时归档曾处于交接途中。预检现先登记迭代器和临时文件的关闭操作，再退出数据库会话。会话退出成功后移交给响应。发生异常时先关闭迭代器，再关闭文件。
- **P2 / FIXED**。保护流的交付任务登记到应用生命周期，正常关闭流程在释放数据库引擎前等待任务清理。在普通断连及请求取消时，停止信号阻止后续范围检查和取片。已发起的同步调用返回后，由响应任务关闭迭代器和临时归档。已受理的 SSE 模型任务继续按原幂等键收尾。

### 公开反馈和结束会话的事务回滚

- **P1 / FIXED**。公开状态和评价的冲突转换覆盖接口体、评分刷写与序列化后的复核。结束会话把过期调用回收、访客结束、会话状态与成功审计的刷写纳入同一转换边界。会话、访客、Agent、模型调用与工具执行的加锁顺序沿用现有约定。
- **PASS（源码）**。同一请求使用函数范围的共享数据库会话。锁冲突或快照冲突穿过依赖退出栈，回滚评分、会话及访客状态、模型调用、工具执行和相应审计，再返回 `409 source_review_busy`。被拒绝的写请求可以另存失败审计。提交阶段的连接故障沿用数据库错误路径，提交结果需要独立核实。

### 静态检查与验收边界

- **PASS**。Ruff、175 个文件的格式检查、133 个 Python 3.11 AST、TypeScript `tsc --noEmit`、JavaScript 与 HTML 资源检查、276 个发布文件的链接与敏感模式检查。四个 Router 的 OpenAPI 含 73 个操作，核对两个 SSE、ZIP、公开状态、评价读写和结束会话的 7 个契约，以及 4 个公开路由的共享函数范围会话。
- **PASS**。复核 ASGI 写入与终态、资源移交与关闭、访客依赖退出和回滚的源码顺序。PostgreSQL 方言编译 13 条 NOWAIT 表达式、44 张 ORM 表和 48 个索引。21 个迁移离线生成 SQL，核对 `0021_accounting_precision` 和 37 张表的 ENABLE/FORCE RLS 与租户策略。
- **PASS**。Git 空白检查、HEAD、暂存区及工作树基线比对。94 个既有未提交路径均保留，其中 86 个字节完全一致。8 个增量文件是 `http_delivery.py`、`main.py`、`api/product_capabilities.py`、`api/public_delivery.py`、`services/public_delivery.py`、本报告、部署和 Widget 集成说明。
- **NOT_RUN**。实际 SSE/ZIP 背压、断连与截断、运行中同步线程与临时文件清理、关闭时序、代理、浏览器、模型、数据库事务与锁竞争。空正文的背压依据来自锁定的 Uvicorn HTTP 实现。授权提交到网络发送仍存在交接窗口。停止信号无法立即打断已发起的同步 I/O，强制退出时的清理也需要另行验收。
- **BLOCKED**。数据库验收、无法证明安全的物理擦除及 S3 全版本、副本和备份清理。

## 38. 2026-12-09 流式响应完成确认、停机收尾和提交故障

以 `main` 的 `c59906a` 和 94 个既有未提交路径为基线。三位 Terra 分别复核客户端、停机资源归属和公开接口事务。

### SSE 发送超时与客户端完成确认

- **P2 / FIXED**。React 和旧版客户端原先在解析到 SSE 终态帧后立即返回。Uvicorn 的 HTTP 实现会分别写入正文与协议结束标记，后者仍可能丢失。读端现在最多等待 10 秒，确认 Fetch 正常读到正文结束后才接受终态。缺少终态、传输截断或等待超时时丢弃预览，保留原幂等键。
- **PASS（源码）**。单次 ASGI 发送仍取 60 秒与已知授权剩余期限中的较短者。发送中断时响应保持未完成，Uvicorn 关闭传输。ZIP 读取失败显示重新下载提示。只有完整读取、文件非空且字节数匹配 `Content-Length` 才提供 ZIP。

### 重复取消、导出线程与停机

- **P1 / FIXED**。旧关闭流程的 `gather` 会把对 lifespan 的直接取消传给交付任务。同一导出如果还在同步线程中，可能过早离开资源所有者或丢失预检结果。关闭流程现在屏蔽取消传播，按交付任务、已受理模型任务、入口租约释放的顺序等待，再销毁连接池，之后传递关闭取消信号。导出继续由交付任务等待工作线程返回，依次关闭迭代器和临时归档。
- **P2 / FIXED**。已获得的入口租约原先在请求退出时单独释放，重复取消可能让释放线程落在连接池回收之后。请求开始等待准入前就登记其清理任务，覆盖已取得租约、准入迟到及请求取消。未确认的租约由现有有效期回收。
- **P2 / FIXED**。镜像内 Uvicorn 设置 150 秒请求排空上限，为应用关闭留出时间。Compose 的 180 秒停止宽限期包含请求排空和清理，用尽后可强制退出。

### 公开反馈和结束会话

- **PASS（源码）**。评价和状态接口在序列化后复核授权，结束会话在刷写状态后检查凭证期限。共享的函数范围数据库依赖在发送响应前退出。授权复核失败时，评价、访客结束、会话状态、调用回收和对应业务审计在当前事务内回滚。
- **P1 / FIXED**。数据库依赖分开刷写与提交。明确收到 `55P03`、`40001` 或 `40P01` 时返回 `409 source_review_busy`。提交阶段断连或数据库报告完成状态不明时返回 `503 transaction_outcome_unknown`。回滚阶段的驱动故障会使会话失效，并保留原错误分类。两套客户端提示先核对状态，失败审计使用 `request.commit_unconfirmed` 标注确认丢失。上述未知结果分类覆盖请求依赖管理的提交。服务内显式提交仍使用各自的故障处理。

### 静态检查与验收边界

- **PASS**。Ruff、175 个文件的格式检查、133 个 Python 3.11 AST、TypeScript `tsc --noEmit`、旧版 JavaScript 和 HTML 资源检查，以及 276 个发布文件的链接和已知敏感模式扫描。四个 Router 的 OpenAPI 共 73 个操作，核对两个 SSE、ZIP、状态、评价读写和结束会话共 7 个契约，以及 4 个公开路由的共享函数范围数据库依赖。
- **PASS**。静态核对终态确认、取消保护、临时文件所有权、数据库事务退出顺序、Dockerfile 执行参数及 Compose 停止宽限。PostgreSQL 方言编译 12 条 NOWAIT 表达式、44 张 ORM 表和 48 个索引。离线 SQL 包含 21 个迁移及 37 张表的 ENABLE/FORCE RLS 和租户策略。
- **PASS**。Git 空白检查和工作区基线比对。94 个既有未提交路径均保留，82 个内容散列一致，HEAD 及暂存区保持原状。本轮改动 15 个路径，覆盖流式客户端、入口清理、应用关闭、请求事务和错误映射、审计、镜像启动参数以及相关交付文档。迁移和依赖锁文件保持原状。
- **NOT_RUN**。真实 SSE/ZIP 背压和截断、代理转发、线程及文件回收、关闭时序、数据库竞争与提交故障、构建、浏览器及模型。停止信号依赖在途同步调用返回，操作系统强制结束可能打断清理。授权复核事务与网络发送之间仍有交接窗口。客户端只能判断 Fetch 看到的正文是否结束，代理对截断的处理仍需验收。
- **BLOCKED**。数据库验收、无法证明安全的物理擦除及 S3 全版本、副本和备份清理。

## 39. 2026-12-09 同键恢复、停机登记与访客状态核对

从 `main` 的 `c59906a` 和 97 个既有未提交路径继续。三位 Terra 分别复核 SSE 读取、流式资源排空和公开访客事务。

### SSE 终态、EOF 与原请求键

- **P1 / FIXED**。访客客户端曾将 SSE 交付阶段结果未知的 404 当成会话失效并清空待确认键。终态错误现在携带结果是否未知。访客界面按当前授权复核历史，独立交付失败保留原会话下的请求键。清理会话时按原会话另存未决的输入摘要和键，新会话使用自己的键。
- **P2 / FIXED**。终态返回前先确认 HTTP EOF，再核对状态和调用或消息标识。超时、截断、取消或不完整回执保留原键。`pending` 继续视为运行中。页面离开会取消访客的流式读取并撤下预览。人工路由明确拒绝后允许按当前会话状态调整同键请求的路由。

### 停机时的导出线程、临时文件和入口租约

- **P1 / FIXED**。关闭流程原先只等待一批任务快照。现在先停止接受新的入口准入和流式交付，即使旧请求稍后到达响应阶段也会收到脱敏的 503。任务登记仍先于首次异步等待，关闭流程按交付、模型、入口租约的顺序等待，再释放连接池。导出预检和取片由已登记的交付任务等待，迭代器与临时归档在任务退出前关闭。

### 公开反馈和结束会话的结果核对

- **P1 / FIXED**。结束提交确认丢失时，普通访客接口此前无法区分已结束和凭证失效。新增只读 `GET /api/v1/public/{pid}/sessions/{sid}/lifecycle`，只返回当前 `active` 或 `ended`。使用原凭证校验当前发布、站点、签名、有效期及租户和会话绑定，在 NOWAIT 行锁与函数范围事务内完成复核。只有该接口接受仍有效的已结束凭证。无法授权核对时状态保持未知。
- **P1 / FIXED**。两套访客界面保存待核对状态并暂停历史展示与轮询，隔离已发出的旧请求。结束结果未知后由用户显式读取生命周期。评价结果未知后通过 GET 核对当前保存值。读回只反映查询时的状态。离线 Demo 支持同一生命周期契约。

### 静态检查、提交范围与验收边界

- **PASS**。对独立拟提交树执行 Ruff、174 个文件的格式检查、133 个 Python 3.11 AST、TypeScript `tsc --noEmit`、JavaScript 和 HTML 资源检查、273 个发布文件的本地链接与已知敏感模式扫描。工作树也通过 TypeScript 检查。
- **PASS**。OpenAPI 包含 74 个操作，核对 8 个相关契约及 5 个公开路由的共享函数范围数据库依赖。PostgreSQL 方言编译 12 条 NOWAIT 表达式、44 张 ORM 表和 48 个索引。离线渲染 21 个迁移，核对 37 张表的 ENABLE/FORCE RLS 和策略。
- **PASS**。空白与工作区基线比对通过。本轮修改 13 个路径，97 个既有修改路径均保留，85 个字节内容与基线一致。交付树包含本轮修复及前几轮的应用依赖和部署说明，其中已有增量迁移 `0021_accounting_precision` 随源码交付。隔离验收报告、截图、对应 README 链接及单独的 CI、管理和知识界面改动留在本地。
- **NOT_RUN**。实际网络截断、取消、代理、停机、同步线程及临时归档清理、数据库事务与迁移、浏览器、构建和模型。已进入传输缓冲的字节无法撤回，在途同步 I/O 与操作系统强制停止仍限制清理时序。
- **BLOCKED**。数据库验收、无法证明安全的物理擦除及 S3 全版本、副本和备份清理。

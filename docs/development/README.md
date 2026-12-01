# 开发维护

开发资料按用途分开：约定与测试方法持续维护，发布审计和算法实验保留为有明确日期或基线的记录。了解当前产品行为时，应先读[项目概览](../overview.md)和[功能文档](../features/README.md)。

| 入口 | 用途 |
| --- | --- |
| [开发约定](contributing.md) | 人类开发者与 AI 共用的架构、线程、配置、UI 和验证约束 |
| [测试策略](testing/README.md) | 分类、fixture、Qt 清理、验收阈值与运行方法 |
| [地图测试](testing/map-detection.md) | 固定截图、全图压力评测、稳定窗口与部署回归 |
| [发布指南与记录](releases/README.md) | Windows 构建、CI 门禁、实机验收、审计与修复 |
| [手动发布与三站同步](releases/manual-release.md) | 本地构建、GitHub 发布、Gitee/CNB 镜像及凭据查找规则 |
| [实验记录](experiments/README.md) | 算法评估、固定数据集与 Windows 实战性能记录 |

建议修改流程：确认当前行为和相关约束，修改最小范围，运行对应验证，同步更新主题文档。发布记录中的既有成绩只证明当时的验证，不能替代新变更的检查。

[返回文档总索引](../INDEX.md)

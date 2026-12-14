# Changelog

All notable changes to this agent skill will be documented in this file.

## [Unreleased]

### Added

- 待后续迭代补充

## [1.0.0] - 2026-12-14

### Added

- 华为云 DCS Redis 一键开通 / 复用技能：先查可售规格取当前 region 最小可用单机规格、
  先查后建幂等、按需计费（postPaid）、有界轮询 RUNNING、幂等补齐安全组（ECS 内网段访问 6379）、
  输出内网连接信息（密码遮罩）与含释放命令的创建摘要。
- 纯逻辑层 `dcs_common.py`、云客户端层 `dcs_client.py`、主入口 `provision_dcs.py`。
- 离线单元测试与 dry-run E2E 测试（67 项全部通过）。

### Fixed

- 无
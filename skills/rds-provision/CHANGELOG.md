# Changelog

All notable changes to this agent skill will be documented in this file.

## [Unreleased]

### Added

- 待后续迭代补充

## [1.0.0] - 2026-12-14

### Added

- 华为云 RDS for MySQL 一键开通 / 复用技能：先查后建幂等、按需计费（postPaid）、有界轮询 ACTIVE、
  幂等创建数据库 / 账号 / 白名单、生成连接串写回 env 文件、打印含释放命令的创建摘要。
- 纯逻辑层 `rds_common.py` 与云客户端层 `rds_client.py`、主入口 `provision_rds.py`。
- 离线单元测试与 dry-run E2E 测试。

### Fixed

- 无
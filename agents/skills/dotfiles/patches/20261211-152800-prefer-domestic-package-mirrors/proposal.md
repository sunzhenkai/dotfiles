# 在模块开发约定中补充包管理安装源优先国内镜像原则

- target: agents/skills/dotfiles
- mode: update
- patch: 20261211-152800-prefer-domestic-package-mirrors
- risk: low
- status: proposed

## Intent

在 references/repo.md「模块改动」补充包管理安装脚本默认优先本机已配置的国内镜像源，失败后再回退官方源，不硬编码海外官方源。

## Conflict check

none

## Rationale

避免新增或修改安装脚本时硬编码海外官方源导致内网/国内环境超时失败。

## Files

- `agents/skills/dotfiles/references/repo.md`

## Validation

- `git apply --check --recount agents/skills/dotfiles/patches/20261211-152800-prefer-domestic-package-mirrors/change.patch`
- `git diff --check`
- target tests: `make registry validate`

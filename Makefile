.PHONY: install hooks registry validate test smoke bash32 shellcheck secret-scan skill-hygiene acceptance ci skills-lock-update skills-verify

PROJECT_DIR := $(shell pwd)
LINK_TARGET := $(HOME)/.config/dotfiles

registry:
	python3 src/dotf_core/registry.py validate --strict-handlers

validate: registry

test:
	python3 -m pytest -q

smoke:
	bash scripts/ci/smoke-linux.sh

bash32:
	bash scripts/ci/bash32-check.sh

shellcheck:
	bash scripts/ci/shellcheck-first-party.sh

secret-scan:
	python3 scripts/ci/secret-scan.py

skill-hygiene:
	python3 scripts/ci/skill-hygiene.py

acceptance:
	BASH_BIN="$${BASH_BIN:-bash}" bash scripts/ci/acceptance-isolated-home.sh

ci: registry test shellcheck secret-scan skill-hygiene acceptance smoke bash32

# 把第三方 skills.lock.yaml 升到各 source 当前 HEAD（先审计再写仓库）。
# 警告默认接受并写入；要 fail closed 加 FAIL_ON_WARN=1。
# critical 审计不过的条目会留在旧 revision，不阻断其它 source。
skills-lock-update:
	PYTHONUNBUFFERED=1 python3 src/agents/lock_update.py \
		$(if $(filter 1,$(FAIL_ON_WARN)),--fail-on-warn,) \
		$(if $(filter 1,$(FORCE_AUDIT)),--force-audit,) \
		$(if $(filter 1,$(VERBOSE)),--verbose,) \
		$(if $(AUDIT_LOG),--log-file "$(AUDIT_LOG)",)

# 报告工作区 lock 相对 HEAD 的变化（内容变 / 仅 revision 变 / 条目增删），
# 并按锁定的 revision 重新取上游、逐 layout 核对已装副本。只读，不写任何东西。
#   make skills-verify                 只验内容真变/新增/移除的条目
#   make skills-verify ALL=1           验锁内全部条目
#   make skills-verify IDS=a,b         验指定条目
#   make skills-verify VERBOSE=1       连未受影响的条目与全部 finding 一起打印
skills-verify:
	@PYTHONUNBUFFERED=1 python3 src/agents/lock_verify.py changed $(if $(filter 1,$(VERBOSE)),--verbose,)
	@args="verify"; \
	[ -n "$(ALL)" ] && args="$$args --all"; \
	[ -n "$(IDS)" ] && args="$$args --ids $(IDS)"; \
	[ -n "$(VERBOSE)" ] && args="$$args --verbose"; \
	PYTHONUNBUFFERED=1 python3 src/agents/lock_verify.py $$args

# 启用仓库内 git hooks（commit-msg 校验 `scope: 描述`）
hooks:
	git config core.hooksPath .githooks
	@echo "✓ core.hooksPath=.githooks"

# 备份最多保留 BACKUP_KEEP 份（默认 3），更旧的自动清理
BACKUP_KEEP ?= 3

install:
	@mkdir -p "$(dir $(LINK_TARGET))"; \
	backup() { \
		bak="$(LINK_TARGET).bak.$$(date +%Y%m%d%H%M%S).$$$$"; \
		mv "$(LINK_TARGET)" "$$bak" || exit 1; \
		ls -1d "$(LINK_TARGET)".bak.* 2>/dev/null | sort -r | tail -n +$$(( $(BACKUP_KEEP) + 1 )) | \
			while IFS= read -r old; do rm -rf "$$old"; echo "  已清理旧备份 $$old"; done; \
	}; \
	if [ -L "$(LINK_TARGET)" ] && [ "$$(readlink "$(LINK_TARGET)")" = "$(PROJECT_DIR)" ]; then \
		echo "✓ $(LINK_TARGET) 已指向当前目录，无需更改"; \
	else \
		if [ -L "$(LINK_TARGET)" ]; then \
			echo "⚠ $(LINK_TARGET) 是指向 $$(readlink "$(LINK_TARGET)") 的软链接"; backup; \
		elif [ -e "$(LINK_TARGET)" ]; then \
			echo "⚠ $(LINK_TARGET) 已存在（目录或文件）"; backup; \
		fi; \
		ln -s "$(PROJECT_DIR)" "$(LINK_TARGET)"; \
		echo "✓ 已创建软链接 $(LINK_TARGET) → $(PROJECT_DIR)"; \
	fi

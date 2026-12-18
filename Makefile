.PHONY: install hooks registry validate test smoke bash32 shellcheck secret-scan skill-hygiene acceptance ci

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

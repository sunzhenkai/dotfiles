# 不新增模块级 update 生命周期动词

「更新」容易和升级软件包、pull 仓库、升 lock revision 混在一起。模块动作只保留 install / config / doctor / uninstall / deconfig，Skill 只保留 apply / remove；第三方 revision 仍由维护者改 lock。TUI 可以对 drifted 行放重新执行按钮，但不创造新的模块动作名。

补充：`dotf update` 为独立仓库级便捷命令（等价 `dotf pull` + 展示拉入提交与后续同步提示），不属于模块动作动词，也不执行任何本机安装或配置修改。

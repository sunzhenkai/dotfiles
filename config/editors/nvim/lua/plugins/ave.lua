return {
  {
    "sunzhenkai/ave.nvim",
    -- 启动即加载：<leader>a* 键位要一打开就能用
    event = "VeryLazy",
    config = function()
      local opts = {}
      -- 仅在信任机器通过本机 ~/.envrc 显式开启免确认/关沙箱（export AVE_BYPASS_PERMISSIONS=1）
      if vim.env.AVE_BYPASS_PERMISSIONS == "1" then
        opts.agents = {
          claude = { cmd = { "claude", "--permission-mode", "bypassPermissions" } },
          codex = { cmd = { "codex", "--dangerously-bypass-approvals-and-sandbox" } },
        }
      end
      require("ave").setup(opts)
    end,
  },
}

return {
  {
    "neovim/nvim-lspconfig",
    opts = function(_, opts)
      opts.servers = opts.servers or {}
      -- 默认 single-file：不用 .git 当 root，避免 ~/work 这类巨型库全量扫 md 超时。
      -- 需要跨文件 wiki/引用时，在该笔记库根目录放 .marksman.toml 即可。
      opts.servers.marksman = vim.tbl_deep_extend("force", opts.servers.marksman or {}, {
        root_markers = { ".marksman.toml" },
      })

      local ok_cmp, cmp_lsp = pcall(require, "cmp_nvim_lsp")
      local caps = vim.lsp.protocol.make_client_capabilities()
      if ok_cmp then
        caps = vim.tbl_deep_extend("force", caps, cmp_lsp.default_capabilities())
      end
      if caps.textDocument then
        caps.textDocument.semanticTokens = nil
      end

      opts.servers.gopls = vim.tbl_deep_extend("force", opts.servers.gopls or {}, {
        settings = {
          gopls = {
            -- gopls 0.18+ 的 modifier（signature/number 等）与 LazyVim workaround
            -- 注入的客户端 legend 不一致，会触发 semantic_tokens.lua 报错。
            semanticTokens = false,
          },
        },
        capabilities = caps,
      })

      opts.setup = opts.setup or {}
      -- 阻止 LazyVim go extra 注册错误的 semanticTokens workaround
      opts.setup.gopls = function() end
      return opts
    end,
  },
}

-- https://cmp.saghen.dev/installation.html
return {
    'saghen/blink.cmp',
    event = { 'InsertEnter', 'CmdlineEnter' },
    version = '1.*',
    --- @module 'blink.cmp'
    --- @type blink.cmp.Config
    opts = {
        sources = {
            default = { 'lsp', 'path', 'snippets', 'buffer' },
        },
        keymap = { preset = 'super-tab' }, -- tab to accept
        enabled = function() return not vim.tbl_contains({ "markdown" }, vim.bo.filetype) end,
    },
}

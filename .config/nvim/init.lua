vim.g.mapleader = " "
vim.g.maplocalleader = " "

vim.o.number = true
vim.o.wrap = false
vim.o.tabstop = 4
vim.o.softtabstop = 4
vim.o.shiftwidth = 4

vim.opt.swapfile = false
vim.o.breakindent = true

vim.o.ignorecase = true
vim.o.smartcase = true

vim.o.winborder = "rounded"
vim.o.signcolumn = "yes"
vim.o.cursorline = false
vim.o.scrolloff = 10

vim.o.updatetime = 250
vim.o.timeoutlen = 1000

vim.o.splitright = true
vim.o.splitbelow = true

vim.o.list = true
vim.opt.listchars = { tab = '» ', trail = '·', nbsp = '␣' }

-- Preview substitutions live, as you type!
vim.o.inccommand = 'split'

vim.o.statusline = [[ %<%f%m %y%= %-14.(%l-%L %c%V%) %P ]]

local map = vim.keymap.set
-- system clipboard
map({ "n", "v", "x" }, "<leader>y", '"+y')
map({ "n", "v", "x" }, "<leader>p", '"+p')

-- quickfix
vim.keymap.set("n", "<C-j>", "<cmd>cnext<CR>zz")
vim.keymap.set("n", "<C-k>", "<cmd>cprev<CR>zz")
vim.keymap.set("n", "<M-j>", "<cmd>lnext<CR>zz")
vim.keymap.set("n", "<M-k>", "<cmd>lprev<CR>zz")

-- Clear highlights on search when pressing <Esc> in normal mode
map("n", "<Esc>", "<cmd>nohlsearch<CR>")
-- exit terminal mode
map("t", "<Esc><Esc>", "<C-\\><C-n>")

-- Move selected lines in visual mode
map('x', "J", ":m '>+1<cr>gv=gv")
map('x', "K", ":m '<-2<CR>gv=gv")
-- leader + num to switch tabs
for i = 1, 9 do
	map({ "n" }, "<leader>" .. i, "<cmd>tabnext " .. i .. "<CR>")
end

-- easier time navigating menus
map("i", "<C-j>", "<Down>", { desc = "Next completion item" })
map("i", "<C-k>", "<Up>", { desc = "Previous completion item" })

vim.g.loaded_netrw = 1
vim.g.loaded_netrwPlugin = 1

-- Custom plugins
local jump = require("jump")
local term = require("terminal")
local todo = require("todos")

vim.pack.add({
	{ src = "https://github.com/nvim-mini/mini.nvim" },
})
require("mini.icons").setup()
require("mini.ai").setup()
require('mini.extra').setup()
require("mini.surround").setup()
require("mini.pick").setup({
	mappings = {
		move_down = "<C-j>",
		move_up = "<C-k>",
	},
})

vim.lsp.enable({
	"lua_ls",
	"clangd",
	"rust_analyzer",
	"ty",
	"tinymist",
	"zls",
})
vim.diagnostic.config({
	severity_sort = true,
	float = { border = "rounded", source = "if_many" },
	underline = { severity = vim.diagnostic.severity.ERROR },
	signs = {
		text = {
			[vim.diagnostic.severity.ERROR] = "󰅚 ",
			[vim.diagnostic.severity.WARN] = "󰀪 ",
			[vim.diagnostic.severity.INFO] = "󰋽 ",
			[vim.diagnostic.severity.HINT] = "󰌶 ",
		},
	},
	virtual_text = { severity = { min = vim.diagnostic.severity.WARN } },
})

-- autocomplete
vim.opt.complete:append("o")
vim.opt.completeopt = {
	"menuone",
	"noselect",
	"popup",
	"fuzzy",
}
vim.opt.autocomplete = true

vim.cmd.colorscheme("clarity")

-- Make JumpLabel stand out and always the same
vim.api.nvim_set_hl(0, "JumpLabel", { bg = "#CC0066", fg = "#FFFFFF" })
-- disable greying out unsused
vim.api.nvim_set_hl(0, "DiagnosticUnnecessary", {})

-- highlight after yanking
vim.api.nvim_create_autocmd("TextYankPost", {
	callback = function()
		vim.hl.hl_op()
	end,
})

map('n', 'gd', vim.lsp.buf.definition, { desc = "LSP Goto Definition" })

map({ "n", "x" }, "f", jump.start, { desc = "Jump to text", })
map("o", "r", jump.remote, { desc = "remote jump action"})

-- lsp
map("n", "<leader>q", vim.diagnostic.setqflist)
map("n", "<leader>lf", vim.lsp.buf.format)

-- picking
map("n", "<leader>f", "<cmd>Pick files<CR>")
map("n", "<leader>sh", "<cmd>Pick help<CR>")
map("n", "<leader>sw", "<cmd>Pick grep<CR>")
map("n", "<leader>sg", "<cmd>Pick grep_live<CR>")
map("n", "<leader>sb", "<cmd>Pick buffers<CR>")
map("n", "<leader>sd", "<cmd>Pick diagnostic<CR>")
map("n", "<leader>sm", "<cmd>Pick keymaps<CR>")
map("n", "<leader>sl", function() require("mini.extra").pickers.lsp({ scope = 'document_symbol' }) end)

-- finding files in the neovim config dir
map("n", "<leader>sn", function()
	require("mini.extra").pickers.explorer({ cwd = vim.fn.stdpath("config") })
end)
-- finding files in neovim plugin dir
map("n", "<leader>sp", function()
	require("mini.extra").pickers.explorer({
		cwd = vim.fs.joinpath(vim.fn.stdpath("data"),
			"site", "pack", "core", "opt")
	})
end)

map("n", "<leader>st", function()
	require("mini.extra").pickers.explorer({ cwd = "/home/markus/.cache/todoscratch" })
end)

map({ "n", "t" }, "<C-;>", term.toggle_term)

map("n", "<leader>to", function()
	local filepath = vim.api.nvim_buf_get_name(0)
	local filename = vim.fs.basename(filepath)
	local dir = vim.fs.dirname(filepath)
	local dirname = vim.fs.basename(dir)
	local output = dir .. '/' .. dirname .. '-' .. string.gsub(filename, "%.typ$", ".pdf")

	if not string.find(filename, "%.typ$") then
		print("Failed to open file, File is not a typst file")
		return
	end
	vim.fn.jobstart({ "minipdf", output }, {
		detach = true,
		stdin = "null",
		stdout = "null",
		stderr = "null",
	})
end)

map("n", "<C-p>", function()
    vim.fn.jobstart({
        "chromium",
        "--app=http://127.0.0.1:23635",
    }, {
        detach = true,
        stdout = "null",
        stderr = "null",
    })
end, { desc = "Open Typst preview" })

map("n", "<leader>c", todo.carry_tasks, {
	desc = "Carry unfinished tasks to today",
})

-- making current file executable
vim.api.nvim_create_user_command("Chmod", "!chmod +x %", {})


vim.keymap.set("n", "<leader>e", function()
  require("yazi").open()
end, {
  desc = "Open Yazi",
})

vim.g.loaded_nvim_dir_plugin = 1

vim.api.nvim_create_autocmd("FileType", {
  pattern = "directory",
  callback = function(args)
    local path = vim.api.nvim_buf_get_name(args.buf)

    vim.schedule(function()
      vim.cmd.enew()
      vim.api.nvim_buf_delete(args.buf, { force = true })
      require("yazi").open(path)
    end)
  end,
})

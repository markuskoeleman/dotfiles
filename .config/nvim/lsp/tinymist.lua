---@brief
---
--- https://github.com/Myriad-Dreamin/tinymist
--- An integrated language service for Typst.
---
--- Supported workspace commands:
--- LspTinymistExportSvg, LspTinymistExportPng,
--- LspTinymistExportPdf, LspTinymistExportHtml,
--- LspTinymistExportMarkdown, LspTinymistExportText,
--- LspTinymistExportQuery, LspTinymistExportAnsiHighlight,
--- LspTinymistGetServerInfo, LspTinymistGetDocumentTrace,
--- LspTinymistGetWorkspaceLabels, LspTinymistGetDocumentMetrics,
--- LspTinymistPinMain

local commands = {
	"tinymist.exportSvg",
	"tinymist.exportPng",
	"tinymist.exportPdf",
	"tinymist.exportHtml",
	"tinymist.exportMarkdown",
	"tinymist.exportText",
	"tinymist.exportQuery",
	"tinymist.exportAnsiHighlight",
	"tinymist.getServerInfo",
	"tinymist.getDocumentTrace",
	"tinymist.getWorkspaceLabels",
	"tinymist.getDocumentMetrics",
	"tinymist.pinMain",
}

local function create_tinymist_command(command_name, client, bufnr)
	local operation, subject =
		command_name:match("^tinymist%.([a-z]+)(%u.*)$")

	assert(operation and subject, "Invalid Tinymist command: " .. command_name)

	local action = ({
		export = "Export",
		get = "Get",
		pin = "Pin",
	})[operation]

	assert(action, "Unknown Tinymist command: " .. command_name)

	local display = subject:gsub("(%l)(%u)", "%1 %2")
	local title = action .. " " .. display
	local cmd_name = "Tinymist" .. action .. subject

	local function run()
		client:exec_cmd({
			title = title,
			command = command_name,
			arguments = {
				vim.api.nvim_buf_get_name(bufnr),
			},
		}, { bufnr = bufnr }, function(err, result)
			if err then
				vim.notify(
					"Tinymist: " .. (err.message or vim.inspect(err)),
					vim.log.levels.ERROR
				)
				return
			end

			if result ~= nil then
				vim.notify(vim.inspect(result), vim.log.levels.INFO)
			end
		end)
	end

	return run, cmd_name, title
end

---@type vim.lsp.Config
return {
	cmd = { "tinymist" },
	filetypes = { "typst" },
	root_markers = { ".git" },

	-- Persistent background preview server.
	init_options = {
		preview = {
			background = {
				enabled = true,
			},
		},
	},

	-- Server configuration.
	settings = {
		-- Formatting.
		formatterMode = "typstyle",
		formatterPrintWidth = 100,
		formatterProseWrap = true,

		-- PDF export.
		exportPdf = "onSave",
		outputPath = "$dir/$dir-$name",

		-- Background preview.
		preview = {
			background = {
				args = {
					"--data-plane-host=127.0.0.1:23635",
					"--invert-colors=never",
				},
			},
		},
	},

	on_attach = function(client, bufnr)
		for _, command in ipairs(commands) do
			local fn, name, desc =
				create_tinymist_command(command, client, bufnr)

			vim.api.nvim_buf_create_user_command(
				bufnr,
				"Lsp" .. name,
				fn,
				{
					nargs = 0,
					desc = desc,
					force = true,
				}
			)
		end
	end,
}

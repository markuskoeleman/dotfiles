local M = {}

local api = vim.api
local fn = vim.fn

local state = {
	win = nil,
}

function M.open(path)
	if state.win and api.nvim_win_is_valid(state.win) then
		api.nvim_set_current_win(state.win)
		vim.cmd.startinsert()
		return
	end

	local origin = api.nvim_get_current_win()
	local chooser = fn.tempname()

	if not path then
		path = api.nvim_buf_get_name(0)

		if vim.bo.buftype ~= "" or path == "" then
			path = fn.getcwd()
		end
	end

	local buf = api.nvim_create_buf(false, true)

	vim.bo[buf].bufhidden = "wipe"

	vim.keymap.set("t", "<Esc>", "<Esc>", {
		buffer = buf,
		nowait = true,
		desc = "Forward Escape immediately",
	})

	local width = math.floor(vim.o.columns * 0.9)
	local height = math.floor(vim.o.lines * 0.85)

	local win = api.nvim_open_win(buf, true, {
		relative = "editor",
		width = width,
		height = height,
		anchor = "SW",
		row = vim.o.lines - vim.o.cmdheight,
		col = 0,
		style = "minimal",
		border = "rounded",
		title = " Yazi ",
		title_pos = "center",
	})

	state.win = win

	vim.wo[win].winhighlight = "Normal:NormalFloat"
	vim.wo[win].number = false
	vim.wo[win].relativenumber = false
	vim.wo[win].signcolumn = "no"

	local job = fn.jobstart({
		"yazi",
		"--chooser-file", chooser,
		path,
	}, {
		term = true,

		on_exit = function(_, code)
			vim.schedule(function()
				if api.nvim_win_is_valid(win) then
					api.nvim_win_close(win, true)
				end

				if state.win == win then
					state.win = nil
				end

				if api.nvim_buf_is_valid(buf) then
					api.nvim_buf_delete(buf, { force = true })
				end

				local files = {}

				if fn.filereadable(chooser) == 1 then
					files = fn.readfile(chooser)
					fn.delete(chooser)
				end

				if code ~= 0 or #files == 0 then
					return
				end

				if api.nvim_win_is_valid(origin) then
					api.nvim_set_current_win(origin)
				end

				for _, file in ipairs(files) do
					if file ~= "" then
						fn.bufadd(file)
					end
				end

				vim.cmd.edit(fn.fnameescape(files[1]))
			end)
		end,
	})

	if job <= 0 then
		api.nvim_win_close(win, true)
		state.win = nil
		vim.notify("Failed to start Yazi", vim.log.levels.ERROR)
		return
	end

	vim.cmd.startinsert()
end

return M

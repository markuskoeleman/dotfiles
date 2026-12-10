-- A small, literal-text jump picker inspired by flash.nvim and nvim-jump.
-- Search is limited to the visible lines of the current window.

local M = {}

local api = vim.api
local fn = vim.fn
local ns = api.nvim_create_namespace("personal_jump")

local config = {
	labels = "jfdksla;ghrueiwovmcnxtyqpzb",
	match_hl = "Search",
	label_hl = "JumpLabel",

	-- Match flash.nvim's remote operator defaults.
	remote_op = {
		-- Restore the original window views after the remote motion completes.
		restore = true,
	},
}

-- Initialize labels once when the module is loaded.
local labels = {}
local seen = {}

for i = 1, #config.labels do
	local label = config.labels:sub(i, i)

	if not seen[label] then
		labels[#labels + 1] = label
		seen[label] = true
	end
end

-- Labels are single-byte keys in this picker; cache their byte values once.
local label_bytes = {}
for i, label in ipairs(labels) do
	label_bytes[i] = label:byte()
end

-- Label payloads never change, so build each virt_text table once and reuse it
-- for every label extmark. The API serializes it at call time and never keeps
-- a reference, so sharing is safe.
local label_virt_text = {}
for _, label in ipairs(labels) do
	label_virt_text[label] = { { label, config.label_hl } }
end

-- Constant argument tables, hoisted out of the per-keystroke path.
local getchar_opts = { cursor = "keep" }
local prompt_empty = { { "/", "IncSearch" } }

-- Cached API entry points (one table lookup per call otherwise).
local nvim_command = api.nvim_command
local set_extmark = api.nvim_buf_set_extmark
local clear_namespace = api.nvim_buf_clear_namespace

local running = false

-- True while the namespace may contain our marks, so renders that follow an
-- empty render (including the very first one) can skip the clear call.
local marks_drawn = false

local keys = {
	esc = vim.keycode("<Esc>"),
	cr = vim.keycode("<CR>"),
	bs = vim.keycode("<BS>"),
	del = vim.keycode("<Del>"),
	ctrl_h = vim.keycode("<C-h>"),
	ctrl_u = vim.keycode("<C-u>"),
	ctrl_c = vim.keycode("<C-c>"),
	exit_op = vim.keycode("<C-\\><C-n>"),
}

local function get_visible_lines(win, buf)
	local info = fn.getwininfo(win)[1]
	if not info then
		return {}, 0
	end

	local top = info.topline
	local bottom = info.botline
	local lines = api.nvim_buf_get_lines(buf, top - 1, bottom, false)

	return lines, top - 1
end

local function lowercase_lines(lines)
	local lower_lines = {}

	for i, line in ipairs(lines) do
		-- Pure-ASCII lines (nearly all of them) are lowered in-process, which
		-- skips one Lua -> Vimscript call per line. Lines containing any
		-- multi-byte sequence still go through tolower() so Unicode case
		-- folding behaves exactly as before.
		if line:find("[\128-\255]") then
			lower_lines[i] = fn.tolower(line)
		else
			lower_lines[i] = line:lower()
		end
	end

	return lower_lines
end

-- Match records contain only their stable position and a label slot. Their end
-- column is derived from the active query, so prefix extensions can reuse the
-- exact same match objects instead of allocating a new table for each match.
--
-- Ordering is "nearest to the cursor first, then top-to-bottom, then
-- left-to-right". Sorting tables with a Lua comparator costs a Lua call per
-- comparison, so instead each match gets one numeric key
--     key = distance * n + scan_index
-- and plain numbers are sorted with table.sort's built-in comparison. Scan
-- order is already top-to-bottom, left-to-right, so using it as the low part
-- of the key reproduces the tie-breaking rules exactly. The cursor sits inside
-- the visible window, so `distance` stays small and key < 2^53 is guaranteed
-- for any realistic window.
local function find_matches(source_lines, needle, start_row, columns, cursor_pos_num)
	local rows, cols, keys = {}, {}, {}
	local n = 0
	local base = start_row * columns - cursor_pos_num
	local abs = math.abs

	for row, line in ipairs(source_lines) do
		local from = 1
		local len = #line
		local row0 = row - 1
		local row_base = base + row0 * columns

		while from <= len do
			local first = line:find(needle, from, true)
			if not first then
				break
			end

			n = n + 1
			rows[n] = row0
			cols[n] = first - 1
			-- Same distance as before: |(start_row + row0) * columns + col0 - cursor|
			keys[n] = abs(row_base + first - 1)

			-- Advance one byte to retain overlapping matches.
			from = first + 1
		end
	end

	for i = 1, n do
		keys[i] = keys[i] * n + (i - 1)
	end
	table.sort(keys)

	local matches = {}
	for i = 1, n do
		local idx = keys[i] % n + 1
		matches[i] = { row = rows[idx], col = cols[idx], label = false }
	end

	return matches
end

-- Every candidate in `previous` already matches the query minus its last
-- character, so only the appended character (the final `added_len` bytes of
-- `needle`) needs checking, at its exact byte offset. A one-byte compare rejects
-- nearly everything without allocating; multi-byte characters then confirm the
-- remaining bytes. Candidates are shared references to the previous prefix's
-- match objects, so only the result array is allocated.
local function extend_matches(previous, source_lines, needle, added_len)
	local matches = {}
	local count = 0
	local offset = #needle - added_len + 1 -- index of the new character in needle
	local first_byte = needle:byte(offset)
	local tail = added_len > 1 and needle:sub(offset) or nil

	for i = 1, #previous do
		local match = previous[i]
		local line = source_lines[match.row + 1]
		local pos = match.col + offset

		if line:byte(pos) == first_byte
			and (not tail or line:sub(pos, pos + added_len - 1) == tail)
		then
			count = count + 1
			matches[count] = match
		end
	end

	return matches
end

local function assign_labels(matches, source_lines, needle_len, used_labels)
	local forbidden = {}

	-- Labels that could extend the current literal query are not available.
	-- Use byte values here to avoid allocating one-character substrings. The
	-- same pass clears labels left over from the previous render.
	for _, match in ipairs(matches) do
		match.label = false

		local next_char = source_lines[match.row + 1]:byte(match.col + needle_len + 1)
		if next_char then
			forbidden[next_char] = true
		end
	end

	local available = {}
	for i, label in ipairs(labels) do
		if not forbidden[label_bytes[i]] then
			available[#available + 1] = label
		end
	end

	local active = {}
	local available_set = {}
	for _, label in ipairs(available) do
		available_set[label] = true
	end

	-- Numeric row/column keys avoid constructing "row:col" strings on every
	-- render. Match positions are zero-based, so row 0 and col 0 are valid keys.
	for _, match in ipairs(matches) do
		local row_labels = used_labels[match.row]
		local label = row_labels and row_labels[match.col]

		if label and available_set[label] then
			match.label = label
			active[label] = match
			available_set[label] = nil
		end
	end

	-- Assign remaining labels in proximity order.
	local next_label = 1
	for _, match in ipairs(matches) do
		if not match.label then
			while available[next_label]
				and not available_set[available[next_label]]
			do
				next_label = next_label + 1
			end

			local label = available[next_label]
			if not label then
				break
			end

			match.label = label
			active[label] = match

			local row_labels = used_labels[match.row]
			if not row_labels then
				row_labels = {}
				used_labels[match.row] = row_labels
			end
			row_labels[match.col] = label

			available_set[label] = nil
			next_label = next_label + 1
		end
	end

	return active
end

-- Decorations are rebuilt from scratch on every render. Clearing the namespace
-- once (limited to the rows we decorate) replaces tracking extmark ids and
-- issuing one or two pcall'd nvim_buf_del_extmark calls per match that dropped
-- out of the candidate set. Surviving matches were being rewritten on every
-- render anyway, so the number of set_extmark calls is unchanged.
local function render(
	buf,
	lines,
	lower_lines,
	start_row,
	state,
	used_labels
)
	local current = state[#state]

	if marks_drawn then
		clear_namespace(buf, ns, start_row, start_row + #lines)
		marks_drawn = false
	end

	if current.query == "" then
		api.nvim_echo(prompt_empty, false, {})
		nvim_command("redraw")

		return {}
	end

	local needle_len = #current.needle
	local source_lines = current.insensitive and lower_lines or lines
	local active = assign_labels(
		current.matches,
		source_lines,
		needle_len,
		used_labels
	)

	-- One options table per kind of mark, mutated in place between calls. The
	-- API converts it on every call and keeps no reference to it.
	local hl_opts = {
		end_row = 0,
		end_col = 0,
		hl_group = config.match_hl,
		priority = 200,
	}
	local label_opts = {
		virt_text = false,
		virt_text_pos = "overlay",
		priority = 201,
	}

	if current.matches[1] then
		marks_drawn = true
	end

	for _, match in ipairs(current.matches) do
		local row = start_row + match.row
		local col = match.col
		local end_col = col + needle_len

		hl_opts.end_row = row
		hl_opts.end_col = end_col
		set_extmark(buf, ns, row, col, hl_opts)

		local label = match.label
		if label then
			label_opts.virt_text = label_virt_text[label]
			label_opts.virt_text_pos = end_col >= #lines[match.row + 1] and "eol" or "overlay"
			set_extmark(buf, ns, row, end_col, label_opts)
		end
	end

	api.nvim_echo({ { "/" .. current.query, "IncSearch" } }, false, {})
	nvim_command("redraw")

	return active
end

local function is_printable_input(char)
	if char == "" then
		return false
	end

	local first = char:byte(1)
	-- getcharstr() encodes special keys with K_SPECIAL (0x80). Ignore those,
	-- along with control characters that are not handled explicitly.
	return first ~= 0x80 and first >= 32 and first ~= 127
end

------------------------------------------------------------------------
-- Remote operator support (based on flash.nvim's remote_op lifecycle).
------------------------------------------------------------------------

-- Save the views of all windows in the current tab. The picker itself only
-- searches the current window, but restoring the complete tab layout mirrors
-- Flash's behavior and also handles motions that visit another window.
local function save_views()
	local current_win = api.nvim_get_current_win()
	local wins = {}

	local function collect(node)
		if node[1] == "leaf" then
			wins[#wins + 1] = node[2]
		else
			for _, child in ipairs(node[2]) do
				collect(child)
			end
		end
	end

	collect(fn.winlayout())

	local views = {}
	for _, win in ipairs(wins) do
		if api.nvim_win_is_valid(win) then
			views[win] = {
				buf = api.nvim_win_get_buf(win),
				view = api.nvim_win_call(win, fn.winsaveview),
			}
		end
	end

	return function()
		for win, saved in pairs(views) do
			-- Only restore a view into the buffer it was saved from; if the
			-- window shows something else by now, the saved view is meaningless.
			if api.nvim_win_is_valid(win) and api.nvim_win_get_buf(win) == saved.buf then
				if api.nvim_buf_is_valid(saved.buf) and vim.bo[saved.buf].buftype ~= "terminal" then
					pcall(api.nvim_win_call, win, function()
						fn.winrestview(saved.view)
					end)
				end
			end
		end

		if api.nvim_win_is_valid(current_win) then
			pcall(api.nvim_set_current_win, current_win)
		end

		views = {}
	end
end

-- Exit operator-pending mode before replaying the operator at the target.
-- This is the same feedkeys sequence used by flash.nvim.
local function exit_operator()
	api.nvim_feedkeys(keys.exit_op, "nx", false)
	api.nvim_feedkeys(keys.esc, "n", false)
end

-- Flash checks Neovim's internal no_mapping flag before restoring views.
-- Load FFI lazily so normal jumps pay no cost and do not require it.
local ffi_c
local function mappings_enabled()
	if not ffi_c then
		local ffi = require("ffi")
		-- Another plugin (including Flash) may already have declared this symbol.
		pcall(ffi.cdef, "int no_mapping;")
		ffi_c = ffi.C
	end

	return ffi_c.no_mapping == 0
end

-- Wait for a condition using libuv's check phase, as Flash's Util.on_done does.
-- This avoids relying on an arbitrary delay such as defer_fn(..., 10).
local function on_done(done, callback)
	local uv = vim.uv or vim.loop
	local check = assert(uv.new_check())

	local poll = vim.schedule_wrap(function()
		if check:is_closing() then
			return
		end

		if done() then
			check:stop()
			check:close()
			callback()
		end
	end)

	check:start(poll)
end

local function restore_remote(remote_state)
	local restore = vim.schedule_wrap(remote_state.restore)

	-- First wait for Neovim to finish processing the user's mappings. A mapped
	-- motion can still be executing after operator-pending mode has changed.
	local enabled = mappings_enabled()
	if not enabled then
		return on_done(mappings_enabled, function()
			restore_remote(remote_state)
		end)
	end

	-- Then wait until the replayed operator and its motion have completed.
	if fn.mode(1):sub(1, 2) == "no" then
		return on_done(function()
			return fn.mode(1):sub(1, 2) ~= "no"
		end, function()
			restore_remote(remote_state)
		end)
	end

	-- Change operators finish only after the user leaves Insert mode.
	if fn.mode() == "i" and remote_state.operator == "c" then
		api.nvim_create_autocmd("InsertLeave", {
			once = true,
			callback = restore,
		})
	else
		restore()
	end
end

local function perform_remote(win, target, start_row, remote_state)
	-- Cancel the original operator-pending state, then replay it from the
	-- selected match in a scheduled callback, as Flash does.
	exit_operator()

	vim.schedule(function()
		-- The target position belongs to the buffer the picker searched. If the
		-- window shows a different buffer by now, do not jump into it.
		if not api.nvim_win_is_valid(win) or api.nvim_win_get_buf(win) ~= remote_state.buf then
			return
		end

		api.nvim_set_current_win(win)
		api.nvim_win_set_cursor(win, {
			start_row + target.row + 1,
			target.col,
		})

		-- Temporarily remove a mapping on the operator itself so replaying
		-- the operator invokes Neovim's built-in operator, not the mapping.
		local opmap = fn.maparg(remote_state.operator, "", false, true)
		local has_opmap = type(opmap) == "table" and not vim.tbl_isempty(opmap)

		if has_opmap then
			pcall(vim.keymap.del, "", remote_state.operator)
		end

		-- Re-enter the original operator with its original register. The user
		-- now supplies the motion (iw, ip, a", a motion plugin, etc.).
		api.nvim_input('"' .. remote_state.register .. remote_state.operator)

		-- Restore the operator mapping after the replay has been queued, then
		-- restore all saved window views when the operation is truly finished.
		vim.schedule(function()
			if has_opmap then
				pcall(fn.mapset, opmap.mode, false, opmap)
			end

			if config.remote_op.restore then
				restore_remote(remote_state)
			end
		end)
	end)
end

local function start(remote)
	if running then
		if remote then
			exit_operator()
		end
		return
	end

	local win = api.nvim_get_current_win()
	local buf = api.nvim_win_get_buf(win)
	if not api.nvim_buf_is_valid(buf) then
		if remote then
			exit_operator()
		end
		return
	end

	local remote_state
	if remote then
		-- Fail before opening the picker if the LuaJIT FFI hook used by
		-- Flash-style mapping synchronization is unavailable.
		local ffi_ok, ffi_err = pcall(mappings_enabled)
		if not ffi_ok then
			vim.notify(
				"Remote actions require LuaJIT FFI (used to detect mapping completion): " .. tostring(ffi_err),
				vim.log.levels.ERROR,
				{ title = "jump.lua" }
			)
			exit_operator()
			return
		end

		local mode = fn.mode(1)
		local operator = vim.v.operator

		if mode:sub(1, 2) ~= "no" or not operator or operator == "" then
			vim.notify(
				"Remote jump must be called in operator-pending mode",
				vim.log.levels.WARN,
				{ title = "jump.lua" }
			)
			return
		end

		remote_state = {
			operator = operator,
			register = vim.v.register,
			buf = buf,
			restore = save_views(),
		}
	end

	local lines, start_row = get_visible_lines(win, buf)
	if #lines == 0 then
		if remote then
			exit_operator()
		end
		return
	end

	local cursor = api.nvim_win_get_cursor(win)
	local columns = vim.o.columns
	local cursor_pos_num = (cursor[1] - 1) * columns + cursor[2]

	running = true
	marks_drawn = false

	-- Lowercase the visible lines only if the first case-insensitive query
	-- actually needs them. The cache is shared by all query prefixes.
	local lower_lines

	-- Prefix states retain match-object references, so backspace is a pop and
	-- extending a query allocates only a result array rather than match tables.
	local state = {
		{
			query = "",
			lower_query = "",
			needle = "",
			has_upper = false,
			matches = {},
			insensitive = true,
		},
	}

	local target
	local used_labels = {}
	local ok, err = xpcall(function()
		local active = render(
			buf,
			lines,
			lower_lines,
			start_row,
			state,
			used_labels
		)

		while true do
			local char = fn.getcharstr(-1, getchar_opts)
			if char == "" or char == keys.esc or char == "\27" or char == keys.ctrl_c or char == "\3" then
				break
			elseif char == keys.cr or char == "\r" or char == "\n" then
				target = state[#state].matches[1]
				break
			elseif char == keys.bs or char == keys.del or char == keys.ctrl_h or char == "\8" or char == "\127" then
				if #state > 1 then
					table.remove(state)
					active = render(
						buf,
						lines,
						lower_lines,
						start_row,
						state,
						used_labels
					)
				end
			elseif char == keys.ctrl_u or char == "\21" then
				state = { state[1] }
				active = render(
					buf,
					lines,
					lower_lines,
					start_row,
					state,
					used_labels
				)
			elseif active[char] then
				target = active[char]
				break
			elseif is_printable_input(char) then
				local previous = state[#state]
				local query = previous.query .. char

				-- lower_query and has_upper depend only on the query text, never on
				-- the current options, so they stay correct if 'ignorecase' or
				-- 'smartcase' change while the prompt is open. Only the new
				-- character is lowered, and ASCII skips the Vimscript call.
				local lower_char = char:byte() < 128 and char:lower() or fn.tolower(char)
				local lower_query = previous.lower_query .. lower_char
				local has_upper = previous.has_upper or lower_char ~= char
				local insensitive = vim.o.ignorecase
					and not (vim.o.smartcase and has_upper)

				local needle = insensitive and lower_query or query
				local source_lines = lines
				if insensitive then
					if not lower_lines then
						lower_lines = lowercase_lines(lines)
					end
					source_lines = lower_lines
				end

				local matches

				-- If case handling becomes less restrictive (for example, an
				-- option is changed during the prompt), rescan so no candidates
				-- are missed. Otherwise filtering the previous prefix is safe.
				if previous.query == "" or previous.insensitive ~= insensitive then
					matches = find_matches(
						source_lines,
						needle,
						start_row,
						columns,
						cursor_pos_num
					)
				else
					matches = extend_matches(
						previous.matches,
						source_lines,
						needle,
						#(insensitive and lower_char or char)
					)
				end

				state[#state + 1] = {
					query = query,
					lower_query = lower_query,
					needle = needle,
					has_upper = has_upper,
					matches = matches,
					insensitive = insensitive,
				}

				active = render(
					buf,
					lines,
					lower_lines,
					start_row,
					state,
					used_labels
				)
			end
		end
	end, debug.traceback)

	pcall(function()
		if marks_drawn and api.nvim_buf_is_valid(buf) then
			api.nvim_buf_clear_namespace(buf, ns, 0, -1)
		end
		marks_drawn = false

		api.nvim_echo({ { "", "Normal" } }, false, {})
		vim.cmd.redraw()
	end)
	running = false

	if target and api.nvim_win_is_valid(win) and api.nvim_buf_is_valid(buf) then
		if remote then
			-- Match Flash's jump-list behavior before leaving operator-pending mode.
			vim.cmd("normal! m'")
			perform_remote(win, target, start_row, remote_state)
		else
			-- Match nvim-jump's simple jumplist behavior.
			vim.cmd("normal! m'")
			api.nvim_win_set_cursor(win, { start_row + target.row + 1, target.col })
		end
	else
		if remote then
			-- The picker was cancelled or failed to find a target. Do not leave
			-- the user's original operator pending.
			exit_operator()
		end

		if not ok then
			local message = tostring(err)
			if not message:lower():find("interrupt", 1, true) then
				vim.notify(message, vim.log.levels.ERROR, { title = "jump.lua" })
			end
		end
	end
end

function M.start()
	return start(false)
end

function M.remote()
	-- Flash's remote action always starts a fresh motion at the selected match
	-- and restores the original window views after that motion completes.
	return start(true)
end

return M

-- Jump labels
local keys = "jfdksla;ghrueiwovmcnxtyqpzb"
local n = #keys

local labels = {}
local targets = {}

JumpLabels = {}

-- Fingers ordered from pinky to index
local fingers = {
    { "qaz", "wsx", "edc", "rfvtgb" },
    { "p;",  "ol",  "ik",  "yuhjnm" },
}

local keyboard = {}

for hand, groups in ipairs(fingers) do
    for finger, group in ipairs(groups) do
        for key in group:gmatch(".") do
            keyboard[key] = {
                hand = hand,
                finger = finger,
                row = ("qwertyuiop"):find(key, 1, true) and 1
                    or ("zxcvbnm"):find(key, 1, true) and -1
                    or 0,
            }
        end
    end
end

-- Score the ergonomics of a key combination
-- Lower scores are better
local function pair_score(a, b)
    -- Alternating hands
    if a.hand ~= b.hand then
        return -6
    end

    -- Repeated keys and same-finger movements
    if a.finger == b.finger then
        return a == b and 14 or 24
    end

    local distance = b.finger - a.finger
    local score

    if distance == 1 then
        -- Inward roll
        score = -4
    elseif distance == -1 then
        -- Outward roll
        score = -2
    else
        -- Non-adjacent fingers
        score = 2
    end

    -- Penalize vertical movement on the same hand
    return score + 4 * math.abs(a.row - b.row)
end

-- Precompute ergonomically ranked two-character labels
local function generate_pairs()
    local pairs = {}

    for i = 1, n do
        local a = keys:sub(i, i)

        for j = 1, n do
            local b = keys:sub(j, j)

            pairs[#pairs + 1] = {
                label = a .. b,
                score = i + j
                    + pair_score(keyboard[a], keyboard[b]),
                order = (i - 1) * n + j,
            }
        end
    end

    table.sort(pairs, function(a, b)
        if a.score == b.score then
            return a.order < b.order
        end

        return a.score < b.score
    end)

    local result = {}

    for i, pair in ipairs(pairs) do
        result[i] = pair.label
    end

    return result
end

local pair_labels = generate_pairs()

-- Render labels in a fixed-width gutter before file icons
Entity:children_add(function(self)
    local file = self._file

    if not file.in_current then
        return ""
    end

    local label = labels[tostring(file.url)]

    if not label then
        return "  "
    end

    return ui.Line {
        ui.Span(label)
            :fg("#181818")
            :bg("#ffcc66")
            :bold(),
        string.rep(" ", 2 - #label),
    }
end, 1500)

-- Clear labels and move the cursor
function JumpLabels.finish(index)
    local target = targets[index]

    labels = {}
    targets = {}

    ui.render()

    if not target then
        return
    end

    local current = cx.active.current
    local files = current.window

    for i = 1, #files do
        if tostring(files[i].url) == target then
            local delta = current.offset + i - 1 - current.cursor

            -- Native movement preserves visual selections
            ya.emit("arrow", { delta })
            return
        end
    end
end

-- Activate jump mode
function JumpLabels.start()
    if #targets > 0 then
        return
    end

    local files = cx.active.current.window
    local count = math.min(#files, n * n)

    if count == 0 then
        return
    end

    local candidates = {}

    for i = 1, count do
        local label
        local on

        if count <= n then
            -- Single-character labels
            label = keys:sub(i, i)
            on = label
        else
            -- Precomputed ergonomic two-character labels
            label = pair_labels[i]
            on = {
                label:sub(1, 1),
                label:sub(2, 2),
            }
        end

        local url = tostring(files[i].url)

        labels[url] = label
        targets[i] = url
        candidates[i] = { on = on }
    end

    ui.render()

    -- Wait for input without blocking the UI
    ya.async(function()
        local ok, index = pcall(ya.which, {
            cands = candidates,
            silent = true,
        })

        -- Return to the synchronous context
        ya.emit("app:lua", {
            ("JumpLabels.finish(%d)"):format(
                ok and index or 0
            ),
        })
    end)
end

vim.opt.background = 'dark'
vim.cmd('highlight clear')
if vim.fn.exists('syntax_on') == 1 then
  vim.cmd('syntax reset')
end
vim.g.colors_name = 'clarity'

-- Palette
local colors = {
  bg = '#181818',
  surface = '#202020',
  math_bg = '#242424',
  raised = '#292929',
  selection = '#383838',
  border = '#3A3A3A',

  muted = '#777777',
  ui_dim = '#888888',
  fg = '#D4D4D4',

  definition = '#FFD166',
  binding = '#72B7FF',
  literal = '#95E68C',
  comment = '#DF9BFF',

  error = '#FF737A',
  warning = '#FFD166',
  info = '#72B7FF',
  hint = '#888888',

  added = '#95E68C',
  changed = '#72B7FF',
  removed = '#FF737A',

  search = '#5B4926',
  diff_add = '#243524',
  diff_change = '#26313D',
  diff_delete = '#382527',
  diff_text = '#394B60',
}

local function highlight(name, style)
  vim.api.nvim_set_hl(0, name, style)
end

local function link(target, groups)
  local style = { link = target }
  for name in groups:gmatch('%S+') do
    highlight(name, style)
  end
end

-- Syntax roles
highlight('ClarityDefinition', { fg = colors.definition })
highlight('ClarityBinding', { fg = colors.binding })
highlight('ClarityLiteral', { fg = colors.literal })
highlight('ClarityComment', { fg = colors.comment })
highlight('ClarityPlain', { fg = colors.fg })

-- Windows and floats
highlight('Normal', { fg = colors.fg, bg = colors.bg })
highlight('NormalNC', { fg = colors.fg, bg = colors.bg })
highlight('NormalFloat', { fg = colors.fg, bg = colors.surface })
highlight('FloatBorder', { fg = colors.border, bg = colors.surface })
highlight('FloatTitle', { fg = colors.definition, bg = colors.surface })
highlight('WinSeparator', { fg = colors.border })
highlight('VertSplit', { fg = colors.border })

-- Cursor and gutter
highlight('Cursor', { fg = colors.bg, bg = colors.fg })
highlight('CursorLine', { bg = colors.surface })
highlight('CursorColumn', { bg = colors.surface })
highlight('ColorColumn', { bg = colors.surface })
highlight('LineNr', { fg = colors.muted })
highlight('CursorLineNr', { fg = colors.fg })
highlight('SignColumn', { fg = colors.muted, bg = colors.bg })
highlight('FoldColumn', { fg = colors.muted })
highlight('Folded', { fg = colors.ui_dim, bg = colors.surface })

-- Whitespace and buffer boundaries
highlight('EndOfBuffer', { fg = colors.bg })
highlight('NonText', { fg = colors.border })
highlight('Whitespace', { fg = colors.border })
highlight('SpecialKey', { fg = colors.ui_dim })

-- Selection and search
highlight('Visual', { bg = colors.selection })
highlight('VisualNOS', { bg = colors.selection })
highlight('Search', { fg = colors.fg, bg = colors.search })
highlight('IncSearch', { fg = colors.bg, bg = colors.definition })
highlight('CurSearch', { fg = colors.bg, bg = colors.definition })
highlight('Substitute', { fg = colors.bg, bg = colors.definition })
highlight('MatchParen', { fg = colors.fg, bg = colors.selection, underline = true })

-- Completion menu
highlight('Pmenu', { fg = colors.fg, bg = colors.surface })
highlight('PmenuSel', { fg = colors.fg, bg = colors.selection })
highlight('PmenuMatch', { fg = colors.definition })
highlight('PmenuMatchSel', { fg = colors.definition, bg = colors.selection })
highlight('PmenuSbar', { bg = colors.surface })
highlight('PmenuThumb', { bg = colors.ui_dim })

-- Status line and tabs
highlight('StatusLine', { fg = colors.fg, bg = colors.raised })
highlight('StatusLineNC', { fg = colors.muted, bg = colors.surface })
highlight('TabLine', { fg = colors.muted, bg = colors.surface })
highlight('TabLineSel', { fg = colors.fg, bg = colors.raised })
highlight('TabLineFill', { bg = colors.surface })
link('StatusLine', 'WinBar WinBarNC')

-- Messages and prompts
highlight('Title', { fg = colors.definition })
highlight('Directory', { fg = colors.binding })
highlight('Question', { fg = colors.binding })
highlight('MoreMsg', { fg = colors.binding })
highlight('ModeMsg', { fg = colors.fg })
highlight('ErrorMsg', { fg = colors.error })
highlight('WarningMsg', { fg = colors.warning })
link('Normal', 'MsgArea')

-- Diffs
highlight('Added', { fg = colors.added })
highlight('Changed', { fg = colors.changed })
highlight('Removed', { fg = colors.removed })
highlight('DiffAdd', { bg = colors.diff_add })
highlight('DiffChange', { bg = colors.diff_change })
highlight('DiffDelete', { fg = colors.removed, bg = colors.diff_delete })
highlight('DiffText', { bg = colors.diff_text })

-- Underlines and spelling
highlight('Underlined', { underline = true })
highlight('SpellBad', { undercurl = true, sp = colors.error })
highlight('SpellCap', { undercurl = true, sp = colors.warning })
highlight('SpellRare', { undercurl = true, sp = colors.info })
highlight('SpellLocal', { undercurl = true, sp = colors.hint })

-- Native syntax stays neutral where declarations and references look alike.
link('ClarityPlain', [[
  Identifier Function Statement Conditional Repeat Label Operator
  Keyword Exception
  PreProc Include Define Macro PreCondit
  Type StorageClass Structure Typedef Constant
  Special SpecialChar Tag Debug Delimiter Noise
]])
link('ClarityLiteral', 'String Character Number Boolean Float')
link('ClarityComment', 'Comment SpecialComment Todo')
link('ErrorMsg', 'Error')

-- Language-specific declarations
link('ClarityDefinition', 'rustFuncName rustIdentifier pythonFunction pythonClass')

-- Markdown
link('ClarityDefinition', [[
  markdownH1 markdownH2 markdownH3 markdownH4 markdownH5 markdownH6
  markdownH1Delimiter markdownH2Delimiter markdownH3Delimiter
  markdownH4Delimiter markdownH5Delimiter markdownH6Delimiter
  markdownHeadingRule
]])
link('ClarityLiteral', 'markdownCode markdownCodeDelimiter')

-- Tree-sitter: definitions, not calls. LSP adds declaration highlighting.
link('ClarityDefinition', '@clarity.definition @function @function.method @type.definition')
link('ClarityBinding', '@clarity.binding')
link('ClarityPlain', [[
  @variable @variable.builtin
  @variable.parameter @variable.parameter.builtin @variable.member
  @constant @constant.builtin @constant.macro
  @module @module.builtin @label
  @type @type.builtin
  @function.call @function.builtin @function.macro
  @function.method.call @method.call @constructor
  @keyword @operator
  @attribute @attribute.builtin @property
  @tag @tag.builtin @tag.attribute
  @character.special
]])
link('ClarityPlain', [[
  @keyword.function @keyword.operator @keyword.return
  @keyword.import @keyword.type @keyword.modifier
  @keyword.repeat @keyword.conditional @keyword.conditional.ternary
  @keyword.coroutine @keyword.exception
  @keyword.directive @keyword.directive.define @keyword.debug
]])
link('ClarityLiteral', [[
  @clarity.literal
  @string @string.documentation @string.regexp @string.escape
  @string.special @string.special.symbol @string.special.url @string.special.path
  @character @boolean @number @number.float @float
]])
link('ClarityLiteral', '@constant.builtin.lua @constant.builtin.cpp @constant.builtin.c')
link('ClarityComment', [[
  @comment @comment.documentation @comment.error
  @comment.warning @comment.todo @comment.note
]])
link('ClarityPlain', [[
  @punctuation @punctuation.bracket @punctuation.delimiter
  @punctuation.special @tag.delimiter
]])

-- Tree-sitter markup
link('ClarityDefinition', [[
  @markup.heading
  @markup.heading.1 @markup.heading.2 @markup.heading.3
  @markup.heading.4 @markup.heading.5 @markup.heading.6
]])
link('ClarityLiteral', '@markup.raw @markup.raw.inline')
link('ClarityPlain', [[
  @markup.raw.block @markup.quote @markup.math
  @markup.link @markup.link.label
]])
highlight('@markup.link.url', { fg = colors.fg, underline = true })
link('ClarityPlain', '@markup.list @markup.list.unchecked')
link('ClarityLiteral', '@markup.list.checked')

highlight('@markup.strong', { bold = true })
highlight('@markup.italic', { italic = true })
highlight('@markup.strikethrough', { strikethrough = true })
highlight('@markup.underline', { underline = true })

-- LSP semantic tokens
-- :highlight clear restores Neovim's default LSP links. Clear the base
-- types that would mask syntax, and leave unstyled modifiers undefined.
local neutral_types = [[
  class decorator enum enumMember event function interface keyword macro method
  modifier namespace operator parameter property struct type typeParameter variable
  builtinType selfKeyword derive deriveHelper formatSpecifier lifetime
  unresolvedReference generic typeAlias union constParameter toolModule punctuation
]]

for token in neutral_types:gmatch('%S+') do
  highlight('@lsp.type.' .. token, {})
end

link('ClarityLiteral', [[
  @lsp.type.string @lsp.type.number @lsp.type.boolean
  @lsp.type.regexp @lsp.type.escapeSequence
]])
link('ClarityComment', '@lsp.type.comment')

highlight('@lsp.mod.deprecated', { strikethrough = true })

local function declarations(target, tokens, language)
  local suffix = language and '.' .. language or ''
  for token in tokens:gmatch('%S+') do
    local prefix = '@lsp.typemod.' .. token
    highlight(prefix .. '.definition' .. suffix, { link = target })
    highlight(prefix .. '.declaration' .. suffix, { link = target })
  end
end

declarations('ClarityDefinition', [[
  function method class struct enum interface type typeAlias union namespace macro
]])
declarations('ClarityBinding', [[
  variable parameter property enumMember constParameter typeParameter
]])
declarations('ClarityBinding', 'const static', 'rust')
declarations('ClarityDefinition', 'operator', 'cpp')

-- Diagnostics
local severities = {
  Error = colors.error,
  Warn = colors.warning,
  Info = colors.info,
  Hint = colors.hint,
  Ok = colors.added,
}

for severity, color in pairs(severities) do
  local style = { fg = color }
  highlight('Diagnostic' .. severity, style)
  highlight('DiagnosticSign' .. severity, style)
  highlight('DiagnosticVirtualText' .. severity, style)
  highlight('DiagnosticVirtualLines' .. severity, style)
  highlight('DiagnosticFloating' .. severity, style)
  highlight('DiagnosticUnderline' .. severity, { undercurl = true, sp = color })
end

-- LSP references and hints
highlight('LspReferenceText', { bg = colors.selection })
link('LspReferenceText', 'LspReferenceRead LspReferenceWrite')
highlight('LspInlayHint', { fg = colors.muted, bg = colors.surface })
link('LineNr', 'LspCodeLens')
link('ClarityBinding', 'LspSignatureActiveParameter')

-- Typst code and markup
highlight('ClarityInherit', {})
link('ClarityInherit', '@lsp.type.function.typst @lsp.type.pol.typst @lsp.type.text.typst')
link('ClarityLiteral', '@lsp.type.number.typst @lsp.type.bool.typst')
link('ClarityLiteral', [[
  typstExprNumber typstExprNumberType typstExprConstant
  typstCodeNumberInteger typstCodeNumberFloat typstCodeNumberLength
  typstCodeNumberAngle typstCodeNumberRatio typstCodeNumberFraction
  typstCodeConstant typstHashtagConstant
]])
link('ClarityDefinition', 'typstMarkupHeading @lsp.type.heading.typst')
link('ClarityLiteral', 'typstMarkupRawInline')
link('ClarityPlain', 'typstMarkupBulletList typstMarkupEnumList')
highlight('typstMarkupBold', { bold = true })
highlight('typstMarkupItalic', { italic = true })
highlight('typstMarkupBoldItalic', { bold = true, italic = true })
highlight('typstMarkupUrl', { fg = colors.fg, underline = true })

-- Native Typst region and its contained tokens share the same background.
highlight('ClarityMath', { fg = colors.fg, bg = colors.math_bg })
highlight('typstMarkupMath', { fg = colors.fg, bg = colors.math_bg })
link('ClarityMath', [[
  typstCodeMath typstHashtagMath
  typstMarkupDollar typstCodeDollar typstHashtagDollar
  typstMathIdentifier typstMathFunction typstMathNumber typstMathSymbol
  typstMathBold typstMathScripts typstMathQuote
]])

-- Tinymist marks math tokens separately from code tokens.
link('ClarityMath', '@lsp.mod.math.typst')
link('ClarityMath', [[
  @lsp.typemod.number.math.typst @lsp.typemod.bool.math.typst
  @lsp.typemod.function.math.typst
  @lsp.typemod.pol.math.typst @lsp.typemod.text.math.typst
]])
link('ClarityMath', '@lsp.type.mathDelimiter.typst @lsp.typemod.delim.math.typst')

-- Optional Tree-sitter support, only if a Typst parser is already running.
highlight('@markup.math.typst', { bg = colors.math_bg })

-- Optional plugins
link('Added', 'GitSignsAdd')
link('Changed', 'GitSignsChange')
link('Removed', 'GitSignsDelete')

link('NormalFloat', [[
  TelescopeNormal TelescopePromptNormal
  TelescopeResultsNormal TelescopePreviewNormal
]])
link('FloatBorder', [[
  TelescopeBorder TelescopePromptBorder
  TelescopeResultsBorder TelescopePreviewBorder
]])
link('PmenuSel', 'TelescopeSelection')
link('ClarityDefinition', 'TelescopeMatching')

link('Whitespace', 'IblIndent IblWhitespace')
highlight('IblScope', { fg = colors.ui_dim })

link('NormalFloat', 'MiniPickNormal')
link('FloatBorder', 'MiniPickBorder')
link('PmenuSel', 'MiniPickMatchCurrent')

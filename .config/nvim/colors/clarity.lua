-- Clarity Dark: native syntax + LSP, with optional built-in Tree-sitter.
-- Neovim 0.11+; truecolor terminal. No extra parsers or plugins required.
vim.opt.background = 'dark'
vim.cmd('highlight clear')
if vim.fn.exists('syntax_on') == 1 then vim.cmd('syntax reset') end
vim.g.colors_name = 'clarity'

local p = {
  bg = '#181818', fg = '#D4D4D4', ui_dim = '#888888', muted = '#777777',
  math_bg = '#242424',
  surface = '#202020', raised = '#292929', border = '#3A3A3A', selection = '#383838',
  definition = '#FFD166', binding = '#72B7FF', literal = '#95E68C', comment = '#DF9BFF',
  error = '#FF737A', warning = '#FFD166', info = '#72B7FF', hint = '#888888',
  added = '#95E68C', removed = '#FF737A', changed = '#72B7FF',
}
local function hl(name, spec) vim.api.nvim_set_hl(0, name, spec) end
local function links(names, target)
  for name in names:gmatch('%S+') do hl(name, { link = target }) end
end

-- Editor chrome: no additional syntax accent hues.
local editor = {
  Normal = {fg=p.fg,bg=p.bg}, NormalNC = {fg=p.fg,bg=p.bg},
  NormalFloat = {fg=p.fg,bg=p.surface}, FloatBorder = {fg=p.border,bg=p.surface},
  FloatTitle = {fg=p.definition,bg=p.surface},
  Cursor = {fg=p.bg,bg=p.fg}, CursorLine = {bg=p.surface}, CursorColumn = {bg=p.surface},
  LineNr = {fg=p.muted}, CursorLineNr = {fg=p.fg}, SignColumn = {fg=p.muted,bg=p.bg},
  ColorColumn = {bg=p.surface}, Folded = {fg=p.ui_dim,bg=p.surface}, FoldColumn = {fg=p.muted},
  WinSeparator = {fg=p.border}, VertSplit = {fg=p.border}, EndOfBuffer = {fg=p.bg},
  NonText = {fg=p.border}, Whitespace = {fg=p.border}, SpecialKey = {fg=p.ui_dim},
  Visual = {bg=p.selection}, VisualNOS = {bg=p.selection},
  Search = {fg=p.fg,bg='#5B4926'}, IncSearch = {fg=p.bg,bg=p.definition},
  CurSearch = {fg=p.bg,bg=p.definition}, Substitute = {fg=p.bg,bg=p.definition},
  MatchParen = {fg=p.fg,bg=p.selection,underline=true},
  Pmenu = {fg=p.fg,bg=p.surface}, PmenuSel = {fg=p.fg,bg=p.selection},
  PmenuSbar = {bg=p.surface}, PmenuThumb = {bg=p.ui_dim},
  PmenuMatch = {fg=p.definition}, PmenuMatchSel = {fg=p.definition,bg=p.selection},
  StatusLine = {fg=p.fg,bg=p.raised}, StatusLineNC = {fg=p.muted,bg=p.surface},
  TabLine = {fg=p.muted,bg=p.surface}, TabLineSel = {fg=p.fg,bg=p.raised}, TabLineFill = {bg=p.surface},
  Title = {fg=p.definition}, Directory = {fg=p.binding}, Question = {fg=p.binding},
  MoreMsg = {fg=p.binding}, ModeMsg = {fg=p.fg}, ErrorMsg = {fg=p.error}, WarningMsg = {fg=p.warning},
  DiffAdd = {bg='#243524'}, DiffChange = {bg='#26313D'}, DiffDelete = {fg=p.removed,bg='#382527'},
  DiffText = {bg='#394B60'}, Added = {fg=p.added}, Changed = {fg=p.changed}, Removed = {fg=p.removed},
  Underlined = {underline=true}, SpellBad = {undercurl=true,sp=p.error},
  SpellCap = {undercurl=true,sp=p.warning}, SpellRare = {undercurl=true,sp=p.info}, SpellLocal = {undercurl=true,sp=p.hint},
}
for name, spec in pairs(editor) do hl(name, spec) end
links('WinBar WinBarNC', 'StatusLine')
links('MsgArea', 'Normal')

-- Four semantic roles; names are also convenient for plugin overrides.
hl('ClarityDefinition', {fg=p.definition})
hl('ClarityBinding', {fg=p.binding})
hl('ClarityLiteral', {fg=p.literal})
hl('ClarityComment', {fg=p.comment})
hl('ClarityPlain', {fg=p.fg})

-- Legacy syntax: prefer neutral when declaration/reference cannot be distinguished.
links('Identifier Function Statement Conditional Repeat Label Operator Keyword Exception PreProc Include Define Macro PreCondit Type StorageClass Structure Typedef Constant Special SpecialChar Tag Debug Delimiter Noise', 'ClarityPlain')
links('String Character Number Boolean Float', 'ClarityLiteral')
links('Comment SpecialComment Todo', 'ClarityComment')
links('Error', 'ErrorMsg')
-- A few native syntax groups that carry more information than their generic links.
links('rustFuncName rustIdentifier pythonFunction pythonClass', 'ClarityDefinition')
links('markdownH1 markdownH2 markdownH3 markdownH4 markdownH5 markdownH6 markdownH1Delimiter markdownH2Delimiter markdownH3Delimiter markdownH4Delimiter markdownH5Delimiter markdownH6Delimiter markdownHeadingRule', 'ClarityDefinition')
links('markdownCode markdownCodeDelimiter', 'ClarityLiteral')

-- Tree-sitter: definitions, not calls. LSP adds declaration highlighting.
links('@clarity.definition @function @function.method @type.definition', 'ClarityDefinition')
links('@clarity.binding', 'ClarityBinding')
links('@variable @variable.builtin @variable.parameter @variable.parameter.builtin @variable.member @constant @constant.builtin @constant.macro @module @module.builtin @label @type @type.builtin @function.call @function.builtin @function.macro @function.method.call @method.call @constructor @keyword @operator @attribute @attribute.builtin @property @tag @tag.builtin @tag.attribute @character.special', 'ClarityPlain')
links('@keyword.function @keyword.operator @keyword.return @keyword.import @keyword.type @keyword.modifier @keyword.repeat @keyword.conditional @keyword.conditional.ternary @keyword.coroutine @keyword.exception @keyword.directive @keyword.directive.define @keyword.debug', 'ClarityPlain')
links('@clarity.literal @string @string.documentation @string.regexp @string.escape @string.special @string.special.symbol @string.special.url @string.special.path @character @boolean @number @number.float @float', 'ClarityLiteral')
links('@constant.builtin.lua @constant.builtin.cpp @constant.builtin.c', 'ClarityLiteral')
links('@comment @comment.documentation @comment.error @comment.warning @comment.todo @comment.note', 'ClarityComment')
links('@punctuation @punctuation.bracket @punctuation.delimiter @punctuation.special @tag.delimiter', 'ClarityPlain')
-- Prose: headings are structural, inline code is a literal-like island.
links('@markup.heading @markup.heading.1 @markup.heading.2 @markup.heading.3 @markup.heading.4 @markup.heading.5 @markup.heading.6', 'ClarityDefinition')
links('@markup.raw @markup.raw.inline', 'ClarityLiteral')
links('@markup.raw.block @markup.quote @markup.math @markup.link @markup.link.label', 'ClarityPlain')
hl('@markup.link.url', {fg=p.fg,underline=true})
links('@markup.list @markup.list.unchecked', 'ClarityPlain')
links('@markup.list.checked', 'ClarityLiteral')
-- Intentional document formatting, unlike automatic styling of code tokens.
hl('@markup.strong', {bold=true}); hl('@markup.italic', {italic=true})
hl('@markup.strikethrough', {strikethrough=true}); hl('@markup.underline', {underline=true})

-- LSP: transparent base groups preserve native syntax / Tree-sitter; declaration/definition
-- modifiers add color. This also neutralizes generic readonly/defaultLibrary effects.
local types = 'class comment decorator enum enumMember event function interface keyword macro method modifier namespace number operator parameter property regexp string struct type typeParameter variable builtinType selfKeyword derive deriveHelper formatSpecifier lifetime unresolvedReference generic typeAlias union constParameter toolModule boolean escapeSequence punctuation'
for token in types:gmatch('%S+') do hl('@lsp.type.' .. token, {}) end
for mod in ('abstract async declaration defaultLibrary definition deprecated documentation modification readonly static mutable reference consuming unsafe injected callable constant controlFlow crateRoot library public private trait associated attribute'):gmatch('%S+') do
  hl('@lsp.mod.' .. mod, {})
  for token in types:gmatch('%S+') do hl('@lsp.typemod.' .. token .. '.' .. mod, {}) end
end
links('@lsp.type.string @lsp.type.number @lsp.type.boolean @lsp.type.regexp @lsp.type.escapeSequence', 'ClarityLiteral')
links('@lsp.type.comment', 'ClarityComment')
for _, mod in ipairs({'definition','declaration'}) do
  for token in ('function method class struct enum interface type typeAlias union namespace macro'):gmatch('%S+') do
    hl('@lsp.typemod.' .. token .. '.' .. mod, {link='ClarityDefinition'})
  end
  for token in ('variable parameter property enumMember constParameter typeParameter'):gmatch('%S+') do
    hl('@lsp.typemod.' .. token .. '.' .. mod, {link='ClarityBinding'})
  end
end
-- Language-specific semantic token types.
for _, mod in ipairs({'definition','declaration'}) do
  for _, token in ipairs({'const','static'}) do
    hl('@lsp.typemod.' .. token .. '.' .. mod .. '.rust', {link='ClarityBinding'})
  end
  hl('@lsp.typemod.operator.' .. mod .. '.cpp', {link='ClarityDefinition'})
end
hl('@lsp.mod.deprecated', {strikethrough=true})

-- Diagnostics are a separate channel, not syntax categories.
for severity, color in pairs({Error=p.error, Warn=p.warning, Info=p.info, Hint=p.hint, Ok=p.added}) do
  hl('Diagnostic' .. severity, {fg=color})
  hl('DiagnosticUnderline' .. severity, {undercurl=true,sp=color})
  for _, prefix in ipairs({'DiagnosticSign','DiagnosticVirtualText','DiagnosticFloating','DiagnosticVirtualLines'}) do
    hl(prefix .. severity, {fg=color})
  end
end
hl('LspReferenceText', {bg=p.selection}); links('LspReferenceRead LspReferenceWrite', 'LspReferenceText')
hl('LspInlayHint', {fg=p.muted,bg=p.surface}); links('LspCodeLens', 'LineNr')
links('LspSignatureActiveParameter', 'ClarityBinding')

-- A few common optional plugins; no dependency on any of them.
links('GitSignsAdd', 'Added'); links('GitSignsChange', 'Changed'); links('GitSignsDelete', 'Removed')
links('TelescopeNormal TelescopePromptNormal TelescopeResultsNormal TelescopePreviewNormal', 'NormalFloat')
links('TelescopeBorder TelescopePromptBorder TelescopeResultsBorder TelescopePreviewBorder', 'FloatBorder')
links('TelescopeSelection', 'PmenuSel'); links('TelescopeMatching', 'ClarityDefinition')
links('IblIndent IblWhitespace', 'Whitespace'); hl('IblScope', {fg=p.ui_dim})
links('MiniPickNormal', 'NormalFloat'); links('MiniPickBorder', 'FloatBorder'); links('MiniPickMatchCurrent', 'PmenuSel')

-- Typst: code literals are green; math tokens are neutral (see math modifier below).
hl('ClarityInherit', {})
links('@lsp.type.function.typst @lsp.type.pol.typst @lsp.type.text.typst', 'ClarityInherit')
links('@lsp.type.number.typst @lsp.type.bool.typst', 'ClarityLiteral')
links('typstExprNumber typstExprNumberType typstExprConstant typstCodeNumberInteger typstCodeNumberFloat typstCodeNumberLength typstCodeNumberAngle typstCodeNumberRatio typstCodeNumberFraction typstCodeConstant typstHashtagConstant', 'ClarityLiteral')
links('typstMarkupHeading @lsp.type.heading.typst', 'ClarityDefinition')
links('typstMarkupRawInline', 'ClarityLiteral')
links('typstMarkupBulletList typstMarkupEnumList', 'ClarityPlain')
hl('typstMarkupBold', {bold=true})
hl('typstMarkupItalic', {italic=true})
hl('typstMarkupBoldItalic', {bold=true,italic=true})
hl('typstMarkupUrl', {fg=p.fg,underline=true})

-- Native Typst region and its contained tokens share the same background.
hl('ClarityMath', {fg=p.fg,bg=p.math_bg})
hl('typstMarkupMath', {fg=p.fg,bg=p.math_bg})
links('typstCodeMath typstHashtagMath typstMarkupDollar typstCodeDollar typstHashtagDollar typstMathIdentifier typstMathFunction typstMathNumber typstMathSymbol typstMathBold typstMathScripts typstMathQuote', 'ClarityMath')
-- Tinymist marks math tokens separately from code tokens.
links('@lsp.mod.math.typst', 'ClarityMath')
links('@lsp.typemod.number.math.typst @lsp.typemod.bool.math.typst @lsp.typemod.function.math.typst @lsp.typemod.pol.math.typst @lsp.typemod.text.math.typst', 'ClarityMath')
links('@lsp.type.mathDelimiter.typst @lsp.typemod.delim.math.typst', 'ClarityMath')

-- Optional Tree-sitter support, only if a Typst parser is already running.
hl('@markup.math.typst', {bg=p.math_bg})

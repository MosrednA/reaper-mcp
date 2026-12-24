-- Runs CODE as one undo point and writes what it returned or printed to ANSWER as JSON.
-- script_tools.py puts CODE, LABEL, FAILURE, ANSWER and SECONDS above this text.
local real = reaper
local output, size, LIMIT = {}, 0, 65536

local function encode(value, depth)
  local kind = type(value)
  if kind == "nil" then return "null" end
  if kind == "boolean" then return tostring(value) end
  if kind == "number" then
    if value ~= value or value == math.huge or value == -math.huge then return "null" end
    return math.type(value) == "integer" and tostring(value) or string.format("%.14g", value)
  end
  if kind == "table" then
    if depth > 8 then return '"(nested too deeply)"' end
    local parts, length = {}, #value
    local keys = 0
    for _ in pairs(value) do keys = keys + 1 end
    if keys == length then
      for i = 1, length do parts[i] = encode(value[i], depth + 1) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    for k, v in pairs(value) do
      parts[#parts + 1] = encode(tostring(k), depth) .. ":" .. encode(v, depth + 1)
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  return '"' .. tostring(value):gsub('[%c"\\]', function(c) return string.format("\\u%04x", c:byte()) end) .. '"'
end

local function show(...)
  local parts = table.pack(...)
  for i = 1, parts.n do parts[i] = tostring(parts[i]) end
  local line = table.concat(parts, "\t")
  if size < LIMIT then output[#output + 1] = line:sub(1, LIMIT - size) end
  size = size + #line + 1
end

-- A dialog would block REAPER and this server; a deferred script would outlive its undo point.
local api = {ShowConsoleMsg = function(text) show((tostring(text):gsub("\n$", ""))) end}
for _, name in ipairs({"defer", "runloop", "atexit", "ShowMessageBox", "MB", "GetUserInputs",
                       "GetUserFileNameForRead"}) do
  api[name] = function() error(name .. " is not available in run_reascript", 2) end
end
local environment = setmetatable({print = show, reaper = setmetatable(api, {__index = real})}, {__index = _G})

local deadline = real.time_precise() + SECONDS
local function run()
  local chunk, problem = load(CODE, "=script", "t", environment)
  if not chunk then error(problem, 0) end
  debug.sethook(function()
    if real.time_precise() > deadline then error("the script took longer than " .. SECONDS .. " s", 0) end
  end, "", 10000)
  return chunk()
end

real.Undo_BeginBlock2(0)
real.PreventUIRefresh(1)
local ok, result = xpcall(run, function(problem) return tostring(problem) end)
debug.sethook()
real.PreventUIRefresh(-1)
real.Undo_EndBlock2(0, ok and LABEL or FAILURE, -1)
real.UpdateArrange()

local answer = '{"ok":' .. tostring(ok) .. ',"output":' .. encode(table.concat(output, "\n"), 0)
  .. (ok and ',"result":' or ',"error":') .. encode(result, 0) .. "}"
local file = assert(io.open(ANSWER, "wb"))
file:write(answer)
file:close()

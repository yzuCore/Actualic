"""The Citrus sandbox: loads Lua scripts and runs their commands with no access to files, the network or Python.

Every run gets a fresh Lua 5.4 state with a memory cap and an instruction budget, so a script can't keep
anything between runs except what it saves through the stores, and a runaway loop is stopped.
"""
from dataclasses import dataclass, field

INSTRUCTION_LIMIT = 5_000_000
SECONDS_LIMIT = 2.0
MEMORY_LIMIT = 32 * 1024 * 1024
MAX_SOURCE = 64 * 1024
COLOURS = ("info", "success", "warning", "danger", "community", "music", "neutral")
PERMISSIONS = ("manage_messages", "manage_guild", "manage_roles", "moderate_members", "kick_members",
               "ban_members", "administrator")


class ScriptError(Exception):
    """A script failed. The message is written for the person who wrote or ran it."""


@dataclass
class Command:
    name: str
    description: str = ""
    usage: str = ""
    permission: str | None = None


@dataclass
class Result:
    replies: list = field(default_factory=list)
    store: dict = field(default_factory=dict)
    user_store: dict = field(default_factory=dict)
    logs: list = field(default_factory=list)


# Runs with the full standard library, then hands the script an environment holding only safe pieces.
BOOTSTRAP = r"""
local source, chunkname, limit, seconds, wanted, ctxdata, storedata, userdata = ...
local LIMIT = "the script took too long and was stopped"
local sethook, cocreate, coresume, clock = debug.sethook, coroutine.create, coroutine.resume, os.clock
local rawpcall, rawxpcall, realsetmetatable, sort = pcall, xpcall, setmetatable, table.sort
local MAX_KEYS, MAX_VALUE, MAX_REPLIES = 200, 2000, 3
local killed = false

local function copy(t) local r = {} for k, v in pairs(t) do r[k] = v end return r end
local function text(value, max, what, level)
  if type(value) == "number" then value = tostring(value) end
  if type(value) ~= "string" then error(what .. " must be text", level or 3) end
  if #value > max then error(what .. " is too long (over " .. max .. " bytes)", level or 3) end
  return value
end

local env = {
  assert = assert, error = error, ipairs = ipairs, next = next, pairs = pairs, select = select,
  tonumber = tonumber, tostring = tostring, type = type, rawequal = rawequal, rawlen = rawlen,
  rawget = rawget, rawset = rawset, getmetatable = getmetatable,
  string = copy(string), table = copy(table), math = copy(math), utf8 = copy(utf8),
  os = { time = os.time, clock = os.clock, date = os.date, difftime = os.difftime },
}
env.string.dump = nil
getmetatable("").__index = env.string
-- Finalisers run outside the script's coroutine, where the instruction budget can't reach them.
env.setmetatable = function(t, mt)
  if type(mt) == "table" and rawget(mt, "__gc") ~= nil then error("__gc metamethods aren't allowed", 2) end
  return realsetmetatable(t, mt)
end
-- Once the budget runs out, every protected call re-raises, so pcall can't keep a loop alive.
local function after(...) if killed then error(LIMIT, 0) end return ... end
env.pcall = function(...) return after(rawpcall(...)) end
env.xpcall = function(...) return after(rawxpcall(...)) end
local logs = {}
env.print = function(...)
  local parts = {}
  for i = 1, select("#", ...) do
    local value = select(i, ...)
    parts[i] = (type(value) == "string" or type(value) == "number") and tostring(value) or type(value)
  end
  if #logs < 50 then logs[#logs + 1] = table.concat(parts, " "):sub(1, 500) end
end

local commands, order = {}, {}
env.command = function(def)
  if type(def) ~= "table" then error("command needs a table, like command { name = ..., run = ... }", 2) end
  local name = text(def.name, 32, "The command name")
  if not name:match("^[a-z][a-z0-9_-]*$") then
    error("Command names use lowercase letters, numbers, - and _, and start with a letter", 2)
  end
  if commands[name] then error("The command " .. name .. " is defined twice", 2) end
  if type(def.run) ~= "function" then error("The command " .. name .. " needs a run function", 2) end
  commands[name] = {
    name = name, run = def.run,
    description = def.description and text(def.description, 200, "The description") or "",
    usage = def.usage and text(def.usage, 100, "The usage") or "",
    permission = def.permission and text(def.permission, 40, "The permission") or false,
  }
  order[#order + 1] = commands[name]
end
env._G = env

local function makestore(data, what)
  local count = 0
  for _ in pairs(data) do count = count + 1 end
  local store = {}
  function store:get(key) return data[text(key, 64, "A key")] end
  function store:delete(key)
    key = text(key, 64, "A key")
    if data[key] ~= nil then data[key] = nil; count = count - 1 end
  end
  function store:set(key, value)
    key = text(key, 64, "A key")
    if value == nil then return store:delete(key) end
    local kind = type(value)
    if kind == "string" then text(value, MAX_VALUE, "A stored value")
    elseif kind == "number" then
      if value ~= value or value == math.huge or value == -math.huge then error("That number can't be stored", 2) end
    elseif kind ~= "boolean" then error("Only text, numbers and true or false can be stored", 2) end
    if data[key] == nil then
      if count >= MAX_KEYS then error(what .. " is full (" .. MAX_KEYS .. " keys)", 2) end
      count = count + 1
    end
    data[key] = value
  end
  function store:increment(key, by)
    local value = (tonumber(store:get(key)) or 0) + (by or 1)
    store:set(key, value)
    return value
  end
  function store:keys()
    local list = {}
    for key in pairs(data) do list[#list + 1] = key end
    sort(list)
    return list
  end
  return store
end

local replies = {}
local function reply(entry)
  if #replies >= MAX_REPLIES then error("A command can reply at most " .. MAX_REPLIES .. " times", 3) end
  replies[#replies + 1] = entry
end
local colours = {}
for _, name in ipairs({ "info", "success", "warning", "danger", "community", "music", "neutral" }) do colours[name] = true end
local function colour(value)
  if value == nil then return "info" end
  if type(value) == "string" and (colours[value] or value:match("^#%x%x%x%x%x%x$")) then return value end
  error("colour must be info, success, warning, danger, community, music, neutral or a #rrggbb code", 3)
end

local ctx
if ctxdata then
  ctx = ctxdata
  storedata, userdata = storedata or {}, userdata or {}
  ctx.store = makestore(storedata, "This server's storage")
  ctx.user_store = makestore(userdata, "Your storage")
  function ctx:reply(message) reply({ kind = "text", text = text(message, 2000, "A reply") }) end
  function ctx:reply_embed(e)
    if type(e) ~= "table" then error("reply_embed needs a table", 2) end
    local fields = {}
    if e.fields ~= nil then
      if type(e.fields) ~= "table" then error("fields must be a list", 2) end
      for i, f in ipairs(e.fields) do
        if i > 25 then error("An embed can have at most 25 fields", 2) end
        if type(f) ~= "table" then error("Each field needs a name and a value", 2) end
        fields[i] = { name = text(f.name or f[1], 256, "A field name"),
                      value = text(f.value or f[2], 1024, "A field value"), inline = f.inline and true or false }
      end
    end
    reply({ kind = "embed", colour = colour(e.colour), fields = fields,
            title = e.title and text(e.title, 256, "The title") or false,
            description = e.description and text(e.description, 4096, "The description") or false,
            footer = e.footer and text(e.footer, 2048, "The footer") or false,
            image = e.image and text(e.image, 512, "The image link") or false })
  end
end

local chunk, problem = load(source, "=" .. chunkname, "t", env)
if not chunk then return false, problem end
local started, count = clock(), 0
local co = cocreate(function()
  chunk()
  if wanted then
    local def = commands[wanted]
    if not def then error("This script no longer has a command called " .. wanted, 0) end
    def.run(ctx)
  end
end)
sethook(co, function()
  count = count + 1
  if killed or count > limit or clock() - started > seconds then killed = true; error(LIMIT, 0) end
end, "", 1000)
local ok, err = coresume(co)
if not ok then
  -- tostring could run a script's __tostring outside the budget, so only plain messages are passed on.
  if type(err) ~= "string" then err = "the script raised a " .. type(err) .. " instead of an error message" end
  return false, err
end
local found = {}
for i, def in ipairs(order) do
  found[i] = { name = def.name, description = def.description, usage = def.usage, permission = def.permission }
end
return true, false, found, replies, storedata, userdata, logs
"""


def available():
    """Whether the Lua runtime is installed."""
    try:
        import lupa.lua54  # noqa: F401
    except ImportError:
        return False
    return True


def _deny(obj, name, setting):
    raise AttributeError("Citrus scripts can't reach Python objects")


def _to_lua(runtime, value):
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, dict):
        return runtime.table_from({_to_lua(runtime, k): _to_lua(runtime, v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return runtime.table_from([_to_lua(runtime, item) for item in value])
    return value


def _to_python(value, depth=0):
    """Lua values as plain Python, with Lua's raw bytes decoded. Tables numbered from 1 become lists."""
    from lupa.lua54 import lua_type

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if lua_type(value) != "table":
        return value
    if depth > 4:
        return {}
    items = list(value.items())[:300]
    if [key for key, _ in items] == list(range(1, len(items) + 1)):
        return [_to_python(item, depth + 1) for _, item in items]
    return {_to_python(key, depth + 1): _to_python(item, depth + 1) for key, item in items
            if isinstance(key, (bytes, int))}


def _execute(source, filename, wanted=None, context=None, store=None, user_store=None):
    from lupa import lua54

    raw = source.encode("utf-8") if isinstance(source, str) else source
    if len(raw) > MAX_SOURCE:
        raise ScriptError(f"{filename} is larger than {MAX_SOURCE // 1024} KB.")
    runtime = lua54.LuaRuntime(register_eval=False, register_builtins=False, attribute_filter=_deny,
                               max_memory=MEMORY_LIMIT, encoding=None)
    try:
        args = [_to_lua(runtime, item) for item in (context, store or {}, user_store or {})]
        outcome = runtime.execute(BOOTSTRAP, raw, filename.encode("utf-8"), INSTRUCTION_LIMIT // 1000,
                                  SECONDS_LIMIT, wanted.encode("utf-8") if wanted else None,
                                  *(args if context is not None else (None, None, None)))
        ok, problem = outcome[0], outcome[1]
        if not ok:
            message = _to_python(problem)
            raise ScriptError("The script used too much memory." if message == "not enough memory" else message)
        return [_to_python(item) for item in outcome[2:]]
    except lua54.LuaMemoryError:
        raise ScriptError("The script used too much memory.") from None
    except lua54.LuaError as error:
        raise ScriptError(str(error).split("\n", 1)[0][:500]) from None


def load_script(source, filename):
    """The commands a script defines. Raises ScriptError if it doesn't load."""
    found = _execute(source, filename)[0]
    commands = []
    for entry in found:
        permission = entry.get("permission") or None
        if permission is not None and permission not in PERMISSIONS:
            raise ScriptError(f"{entry['name']}: permission must be one of {', '.join(PERMISSIONS)}.")
        commands.append(Command(entry["name"], entry.get("description", ""), entry.get("usage", ""), permission))
    return commands


def _store(value):
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items() if isinstance(item, (str, int, float, bool))}


def run_command(source, filename, name, context, store=None, user_store=None):
    """Run one command and return what it replied and saved. Raises ScriptError if it fails."""
    _, replies, saved, mine, logs = _execute(source, filename, name, context, store, user_store)
    return Result(replies if isinstance(replies, list) else [], _store(saved), _store(mine),
                  logs if isinstance(logs, list) else [])

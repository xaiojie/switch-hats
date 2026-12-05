#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Switch 版 DST 最小 Lua mod 的 LayeredFS 实验覆盖层。

输入：解包出来的 romfs（默认 /tmp/dst_romfs）
输出：overlay/atmosphere/contents/010090100E334000/romfs/...

默认 scoped-load（R7）：保留主机启动流程，仅在原 LoadMods 内开启 MODS_ENABLED；
局部修补 mod 目录枚举及旧式 arg 回调，不整文件替换 modindex.lua / mods.lua。
normal / no-mod-load / sync-no-mod-load 是历史失败对照，vanilla 是原版空脚本对照。

用法：
  python3 build_overlay.py --romfs /tmp/dst_romfs
  python3 build_overlay.py --romfs /tmp/dst_romfs --mods "dst-test-mod"
"""

import argparse
import shutil
import sys
from pathlib import Path

TITLE_ID = "010090100E334000"
OVERRIDES = """-- 爬爬的 DST / Switch mod 实验：打开 mod 系统
-- 由 build_overlay.py 生成，覆盖 romfs/scripts/globalvariableoverrides.lua
MODS_ENABLED = true
DISABLE_MOD_WARNING = true

-- 引擎在 PC 上给的是 "../mods/"（见二进制里的 "[string \\"../mods/" 字面量），
-- 主机上那个相对路径解析不到 romfs 内的目录，所以直接指到 romfs 根下的 mods/。
MODS_ROOT = "mods/"

-- 注入的测试 mod 目录名（要和 mods/ 下实际目录一致）
local __DST_MOD_NAMES = { "dst-test-mod" }

if MODS_ENABLED then
	local __real_require = require

	-- 引擎在主机上枚举不到 romfs 内的 mod 目录（TheSim:GetModDirectoryNames 返回空），
	-- 而 UpdateModInfo 只认 modnames/forceddirs。这里在它运行前把 forceddirs 填上，
	-- 让它去 LoadModInfo 把 known_mods 里的 modinfo 读出来，GetModsToLoad 才能往下走。
	local function __inject_mod_dirs()
		if KnownModIndex ~= nil and KnownModIndex.__dst_injected == nil then
			KnownModIndex.__dst_injected = true
			local orig_umi = KnownModIndex.UpdateModInfo
			KnownModIndex.UpdateModInfo = function(self, ...)
				for _, n in ipairs(__DST_MOD_NAMES) do
					self.forceddirs[n] = true
				end
				return orig_umi(self, ...)
			end
		end
	end

	-- mods.lua 的 LoadMods 会 table.insert(package.assetpath, {path = MODS_ROOT..modname.."\\",
	-- manifest = manifest})。我们的测试 mod 没有任何资产（纹理/动画/声音），根本不需要进
	-- assetpath；主机版引擎扫描这个空 mod 目录时会在渲染线程空指针崩溃
	-- （0x4A8 Data Abort @ 0x0, RenderThread，x20+0x158 对象 +0x90 字段为 NULL）。
	-- 所以在 LoadMods 跑完后，把指向测试 mod 的 assetpath 条目整个删掉。
	-- modmain.lua 走的是 kleiloadlua(MODS_ROOT..modname.."/modmain.lua")，不依赖 assetpath，
	-- 删掉不影响 mod 的 Lua 加载。
	local function __strip_mod_assetpath()
		if package ~= nil and package.assetpath ~= nil then
			for i = #package.assetpath, 1, -1 do
				local entry = package.assetpath[i]
				if type(entry) == "table" and type(entry.path) == "string" then
					for _, n in ipairs(__DST_MOD_NAMES) do
						if entry.path:find(n, 1, true) then
							table.remove(package.assetpath, i)
							break
						end
					end
				end
			end
		end
	end

	require = function(name)
		local mod = __real_require(name)
		if type(name) == "string" then
			if name == "modindex" then
				__inject_mod_dirs()
			elseif name == "mods" then
				if ModManager ~= nil and ModManager.LoadMods ~= nil and ModManager.__dst_wrapped == nil then
					ModManager.__dst_wrapped = true
					local orig_lm = ModManager.LoadMods
					ModManager.LoadMods = function(self, ...)
						local ret = orig_lm(self, ...)
						__strip_mod_assetpath()
						return ret
					end
				end
			elseif name:find("multiplayermainscreen", 1, true) then
				if type(mod) == "table" then
					-- 控制台版 redux 主菜单调用了 self.tooltipGetButtonStyle()，只在 PC 版存在
					if mod.tooltipGetButtonStyle == nil then
						mod.tooltipGetButtonStyle = function(self, text) return nil end
					end
					-- 主机版 Mods 界面会原生崩溃，点了就免战：吞掉点击
					if mod.OnModsButton ~= nil then
						mod.OnModsButton = function(self) end
					end
					-- 更彻底：建主菜单时临时把 MODS_ENABLED 关掉，Mods 按钮根本不生成
					if mod.MakeMainMenu ~= nil and mod.__dst_menu_wrapped == nil then
						mod.__dst_menu_wrapped = true
						local __orig_make = mod.MakeMainMenu
						mod.MakeMainMenu = function(self, ...)
							local prev = MODS_ENABLED
							MODS_ENABLED = false
							local ok, err = pcall(__orig_make, self, ...)
							MODS_ENABLED = prev
							if not ok then
								error(err, 0)
							end
						end
					end
				end
			end
		end
		return mod
	end
end

-- 控制台版没有 Workshop 排行榜接口：TopModsPanel 会调 TheSim:QueryTopMods，
-- 主机上这个方法不存在（PC 才有）。补个空实现，面板留空即可。
if TheSim ~= nil and TheSim.QueryTopMods == nil then
	TheSim.QueryTopMods = function(self, callback)
		-- 故意不回调：没有排行榜数据，面板保持空列表
	end
end
"""

MODINFO = """name = "爬爬测试 MOD"
description = "验证 Switch 版能否加载 mod：进入游戏时会拿到一块金块。"
author = "爬爬"
version = "1.0.0"

api_version = 10
dst_compatible = true
client_only_mod = false
all_clients_require_mod = false

priority = 0

server_filter_tags = {}
"""

MODMAIN = """-- 最小验证 mod：主机模拟中的玩家出生时给一块金块
local G = GLOBAL
local label = G.STRINGS.UI.MAINSCREEN.CREATE
if not string.find(label, "[DST-MOD R9]", 1, true) then
    G.STRINGS.UI.MAINSCREEN.CREATE = label .. " [DST-MOD R9]"
end
AddPlayerPostInit(function(inst)
    if G.TheWorld == nil or not G.TheWorld.ismastersim then
        return
    end
    inst:DoTaskInTime(1, function()
        if inst:IsValid() and inst.components.inventory ~= nil then
            local gold = G.SpawnPrefab("goldnugget")
            if gold ~= nil then
                inst.components.inventory:GiveItem(gold)
            end
        end
    end)
end)
"""


MODSETTINGS = """-- 不走 Mods 界面，直接在启动时强制启用测试 mod
-- （Mods 页在主机版会崩：TheSim:QueryTopMods 不存在、还有别的 PC 专有调用）
ForceEnableMod("%s")
DisableModDisabling()
DisableLocalModWarning()
"""

NO_MOD_LOAD = """
-- Diagnostic R2: retain MODS_ENABLED/startup callbacks, skip all mod execution.
-- main.lua loads mods before globalvariableoverrides, so patch the existing
-- singleton now instead of waiting for a later require("mods").
require("mods")
ModManager.LoadMods = function(self, ...)
    print("[DST probe R2 no-mod-load] skipped LoadMods")
end
"""

SYNC_STARTUP = """
-- Diagnostic R3: complete ModSafeStartup before main.lua returns to native code.
-- Only the mod index uses an in-memory startup; world/profile saves are untouched.
require("modindex")
KnownModIndex.Load = function(self, callback)
    self:UpdateModSettings()
    print("[DST probe R3 sync-startup] mod settings ready")
    callback()
end
KnownModIndex.BeginStartupSequence = function(self, callback)
    self.startingup = true
    print("[DST probe R3 sync-startup] initialize now")
    callback()
end
"""

SCOPED_OVERRIDES = """-- DST Switch R9: keep the console startup/menu path.
-- Experimental pure-Lua mod only; no custom assets or worldgen hooks.
MODS_ENABLED = false
MODS_ROOT = "mods/"
DISABLE_MOD_WARNING = true

-- The dedicated server instance manages mods through modoverrides.lua, not
-- through this file. Patching ModManager there is both unnecessary and may
-- stall the server startup (kleiloadlua path resolution differs per instance).
-- Only the frontend (player) instance needs the patches below.
if TheNet ~= nil and TheNet.IsDedicated ~= nil and TheNet:IsDedicated() then
    return
end

local names = { "dst-test-mod" }
require("mods")
require("modindex")

-- On the dedicated server instance, LoadMods calls LoadServerModsFile which
-- issues BeginServerModSetup + DownloadServerMods (Workshop/Steam download).
-- This test mod is local-only; that native network step has no work to do and
-- may block indefinitely on Switch. Replace it with a no-op before LoadMods runs.
if ModManager.LoadServerModsFile ~= nil then
    ModManager.LoadServerModsFile = function(self) end
end

-- mods.lua's shared runmodfn uses Lua 5.0's implicit `arg` table.
-- Switch has no such table. Replace only that shared closure upvalue;
-- keep the installed methods and their existing error-reporting behavior.
local function runmodfn_compatible(fn, mod, modtype)
    return function(...)
        if fn then
            local args = {n = select("#", ...), ...}
            local status, result = xpcall(function()
                return fn(unpack(args, 1, args.n))
            end, debug.traceback)
            if not status then
                print("error calling "..modtype.." in mod "..mod.modname..": "..tostring(result))
                ModManager:RemoveBadMod(mod.modname, result)
                ModManager:DisplayBadMods()
            else
                return result
            end
        end
    end
end
local patched = false
local upvalue_index = 1
while true do
    local name = debug.getupvalue(ModManager.GetPostInitFns, upvalue_index)
    if name == nil then break end
    if name == "runmodfn" then
        debug.setupvalue(ModManager.GetPostInitFns, upvalue_index, runmodfn_compatible)
        patched = true
        break
    end
    upvalue_index = upvalue_index + 1
end
assert(patched, "DST R9: cannot locate mods.lua runmodfn upvalue")

local original_update = KnownModIndex.UpdateModInfo
KnownModIndex.UpdateModInfo = function(self, ...)
    for _, name in ipairs(names) do
        self.forceddirs[name] = true
    end
    return original_update(self, ...)
end

local function pack(...)
    return {n = select("#", ...), ...}
end

local original_load = ModManager.LoadMods
ModManager.LoadMods = function(self, ...)
    -- Only inject mods in the frontend instance. The game instance (after
    -- LOAD_SLOT reset) has a different working directory; kleiloadlua("mods/...")
    -- cannot resolve paths there and will stall. The frontend instance is the
    -- only one that needs to run modmain for the menu marker and postinit hooks.
    if not IsInFrontEnd() then
        return original_load(self, ...)
    end
    KnownModIndex:UpdateModSettings()
    local previous = MODS_ENABLED
    MODS_ENABLED = true
    local result = pack(pcall(original_load, self, ...))
    MODS_ENABLED = previous

    -- This test mod has no assets. Keep its search entry out of native rendering.
    for i = #package.assetpath, 1, -1 do
        local entry = package.assetpath[i]
        if type(entry) == "table" and type(entry.path) == "string" then
            for _, name in ipairs(names) do
                if entry.path:find(name, 1, true) then
                    table.remove(package.assetpath, i)
                    break
                end
            end
        end
    end
    if not result[1] then
        error(result[2], 0)
    end
    return unpack(result, 2, result.n)
end
"""


LUA_LOADER = """-- DST / Switch R13：strict-safe 纯 Lua 私有挂载加载器
-- 由 build_overlay.py --mode lua-loader 生成
--
-- 核心设计（解决 R0-R12 全部问题）：
-- 1. 全程 MODS_ENABLED = false，不建 mods/ 目录、不碰 package.assetpath、不污染 ModManager.mods / enabledmods，
--    彻底绕开 0x4A8 渲染线程崩溃与世界生成查不到 KnownModIndex 的问题。
-- 2. 严格兼容 DST 的 strict.lua：所有外部全局访问一律走 rawget(_G, ...) / rawset(_G, ...)。
-- 3. 世界生成子 VM（worldgen_main.lua，无 TheNet）直接早退，绝不干扰世界生成。
-- 4. 私有列表保存加载好的 mod 环境，仅在 ModManager.GetPostInitFns 返回列表末尾追加用
--    runmodfn_compatible（显式 ...，不依赖 Lua 5.0 arg 表）包装的回调。

rawset(_G, "MODS_ENABLED", false)
rawset(_G, "DISABLE_MOD_WARNING", true)
rawset(_G, "MODS_ROOT", "mods/")

-- 世界生成 VM（worldgen_main.lua）没有 TheNet；直接退出，完全保持原版世界生成
if rawget(_G, "TheNet") == nil then
    return
end

local DST_MODNAME = "dst-test-mod"

local DST_MODINFO = {
    name = DST_MODNAME,
    version = "1.0.0",
    dst_compatible = true,
    client_only_mod = false,
    all_clients_require_mod = false,
    priority = 0,
    server_filter_tags = {},
}

local DST_MODSOURCE = @@MODSOURCE@@

local dst_private_mods = {}
local dst_env_mode = "none"
local dst_state = "new"
local dst_last_err = nil

local function gget(k)
    return rawget(_G, k)
end

local function dst_vm_tag()
    local fn_fe = gget("IsInFrontEnd")
    local fe = (type(fn_fe) == "function") and (fn_fe() and "fe" or "game") or "unk"
    local net = gget("TheNet")
    local ded = (net ~= nil and type(net.IsDedicated) == "function" and net:IsDedicated()) and "ded" or "cli"
    return fe .. "/" .. ded
end

local function dstlog(msg)
    print("[DST-R13 " .. dst_vm_tag() .. "] " .. tostring(msg))
end

rawset(_G, "__dst_r13_log", dstlog)

-- 主菜单状态徽章（全 rawget 判空，绝不触发 strict.lua）
local function dst_stamp_menu()
    local strings = gget("STRINGS")
    if type(strings) ~= "table" then return false end
    local ui = rawget(strings, "UI")
    if type(ui) ~= "table" then return false end
    local ms = rawget(ui, "MAINSCREEN")
    if type(ms) ~= "table" then return false end
    local cur = rawget(ms, "CREATE")
    if type(cur) ~= "string" then return false end
    local base = cur:gsub("%s*%[R13[^%]]*%]$", "")
    local badge
    if dst_state == "done" then
        badge = string.format(" [R13 ok %s]", dst_env_mode)
    elseif dst_last_err ~= nil then
        badge = " [R13 err:" .. tostring(dst_last_err):sub(1, 32) .. "]"
    else
        badge = " [R13 " .. tostring(dst_state) .. "]"
    end
    ms.CREATE = base .. badge
    return true
end

-- 兼容 Switch Lua（无隐含 arg 表）的回调包装器
local function runmodfn_compatible(fn, mod, modtype)
    local _unpack = gget("unpack") or table.unpack
    return function(...)
        if fn then
            local args = {n = select("#", ...), ...}
            local status, result = xpcall(function()
                return fn(_unpack(args, 1, args.n))
            end, debug.traceback)
            if not status then
                local mname = (type(mod) == "table" and mod.modname) or DST_MODNAME
                dstlog("callback error (" .. tostring(modtype) .. " in " .. tostring(mname) .. "): " .. tostring(result))
            else
                return result
            end
        end
    end
end

local function dst_make_fallback_postinit(env)
    env.postinitfns = env.postinitfns or {}
    env.postinitfns.PlayerPostInit = env.postinitfns.PlayerPostInit or {}
    env.postinitfns.PrefabPostInitAny = env.postinitfns.PrefabPostInitAny or {}
    env.postinitfns.PrefabPostInit = env.postinitfns.PrefabPostInit or {}
    env.postinitfns.ComponentPostInit = env.postinitfns.ComponentPostInit or {}
    env.AddPlayerPostInit = function(fn)
        table.insert(env.postinitfns.PlayerPostInit, fn)
    end
    env.AddPrefabPostInitAny = function(fn)
        table.insert(env.postinitfns.PrefabPostInitAny, fn)
    end
    env.AddPrefabPostInit = function(prefab, fn)
        env.postinitfns.PrefabPostInit[prefab] = env.postinitfns.PrefabPostInit[prefab] or {}
        table.insert(env.postinitfns.PrefabPostInit[prefab], fn)
    end
    env.AddComponentPostInit = function(comp, fn)
        env.postinitfns.ComponentPostInit[comp] = env.postinitfns.ComponentPostInit[comp] or {}
        table.insert(env.postinitfns.ComponentPostInit[comp], fn)
    end
end

local function dst_install(trigger)
    if dst_state == "done" then
        dst_stamp_menu()
        return true
    end

    local fn_fe = gget("IsInFrontEnd")
    local isfrontend = (type(fn_fe) == "function") and fn_fe() or false

    local env = {
        GLOBAL = _G,
        modname = DST_MODNAME,
        modinfo = DST_MODINFO,
        MODROOT = "mods/" .. DST_MODNAME .. "/",
        print = print, pairs = pairs, ipairs = ipairs, next = next,
        math = math, table = table, string = string, type = type,
        tostring = tostring, tonumber = tonumber, select = select,
        unpack = gget("unpack") or table.unpack,
        require = require, pcall = pcall, xpcall = xpcall,
        setmetatable = setmetatable, getmetatable = getmetatable,
        rawget = rawget, rawset = rawset, error = error, assert = assert,
        Class = gget("Class"),
        TUNING = gget("TUNING"),
        LEVELCATEGORY = gget("LEVELCATEGORY"),
        GROUND = gget("GROUND"),
        WORLD_TILES = gget("WORLD_TILES"),
        LOCKS = gget("LOCKS"),
        KEYS = gget("KEYS"),
        LEVELTYPE = gget("LEVELTYPE"),
    }
    env.env = env

    -- 优先复用游戏自带的 InsertPostInitFunctions（若已声明），否则用轻量内置实现
    local insert_fn = gget("InsertPostInitFunctions")
    if type(insert_fn) == "function" then
        local ok_ins, ins_err = pcall(insert_fn, env, false, isfrontend)
        if ok_ins and type(env.postinitfns) == "table" then
            dst_env_mode = "mu"
        else
            dstlog("InsertPostInitFunctions failed: " .. tostring(ins_err))
            dst_make_fallback_postinit(env)
            dst_env_mode = "fb"
        end
    else
        dst_make_fallback_postinit(env)
        dst_env_mode = "fb"
    end

    local fn, cerr
    local _loadstring = gget("loadstring")
    local _setfenv = gget("setfenv")
    if type(_loadstring) == "function" then
        fn, cerr = _loadstring(DST_MODSOURCE, "mods/" .. DST_MODNAME .. "/modmain.lua")
        if fn ~= nil and type(_setfenv) == "function" then
            _setfenv(fn, env)
        end
    else
        fn, cerr = load(DST_MODSOURCE, "mods/" .. DST_MODNAME .. "/modmain.lua", "t", env)
    end
    if fn == nil then
        dst_last_err = "compile:" .. tostring(cerr)
        dstlog(dst_last_err)
        dst_stamp_menu()
        return false
    end

    local ok_run, err_run = xpcall(fn, debug.traceback)
    if not ok_run then
        dst_last_err = "run:" .. tostring(err_run)
        dstlog("modmain error (" .. tostring(trigger) .. "): " .. tostring(err_run))
        dst_stamp_menu()
        return false
    end

    -- 仅放进私有列表，绝不污染 ModManager.mods / ModManager.enabledmods！
    table.insert(dst_private_mods, env)
    dst_state = "done"
    dst_last_err = nil

    local n_player = (env.postinitfns and env.postinitfns.PlayerPostInit and #env.postinitfns.PlayerPostInit) or 0
    local n_any = (env.postinitfns and env.postinitfns.PrefabPostInitAny and #env.postinitfns.PrefabPostInitAny) or 0
    dstlog(string.format("installed trigger=%s env=%s player_hooks=%d any_hooks=%d",
        tostring(trigger), dst_env_mode, n_player, n_any))
    dst_stamp_menu()
    return true
end

local function dst_append_private_fns(ret, ftype, id)
    for _, mod in ipairs(dst_private_mods) do
        local pif = mod.postinitfns
        if type(pif) == "table" and pif[ftype] ~= nil then
            local modfns = (id ~= nil) and pif[ftype][id] or pif[ftype]
            if type(modfns) == "table" then
                for _, modfn in ipairs(modfns) do
                    table.insert(ret, runmodfn_compatible(modfn, mod, ftype))
                end
            end
        end
    end
    return ret
end

local function dst_hook_modmanager()
    local mm = gget("ModManager")
    if type(mm) ~= "table" or rawget(mm, "__dst_r13_hooked") then
        return
    end
    mm.__dst_r13_hooked = true

    if type(mm.LoadMods) == "function" then
        local orig_load = mm.LoadMods
        mm.LoadMods = function(self, ...)
            local res = orig_load(self, ...)
            pcall(dst_install, "LoadMods")
            return res
        end
    end

    if type(mm.GetPostInitFns) == "function" then
        local orig_get = mm.GetPostInitFns
        mm.GetPostInitFns = function(self, ftype, id, ...)
            if dst_state ~= "done" then
                pcall(dst_install, "GetPostInitFns:" .. tostring(ftype))
            end
            local ret = orig_get(self, ftype, id, ...)
            if type(ret) ~= "table" then
                ret = {}
            end
            return dst_append_private_fns(ret, ftype, id)
        end
    end
end

dstlog("globalvariableoverrides loaded")
dst_hook_modmanager()

if type(require) == "function" then
    local orig_require = require
    require = function(name, ...)
        local ret = orig_require(name, ...)
        if name == "mods" then
            dst_hook_modmanager()
        elseif name == "strings" or (type(name) == "string" and name:find("multiplayermainscreen", 1, true)) then
            dst_hook_modmanager()
            pcall(dst_install, "require:" .. tostring(name))
            dst_stamp_menu()
        end
        return ret
    end
end

pcall(dst_install, "early")
"""

R12_MODMAIN = """-- R13 最小验证 mod：服务端玩家出生时发一块金块（strict-safe + 双钩去重 + 头顶喊话）
local G = GLOBAL

local function grant_gold(inst, via)
    if inst == nil or rawget(inst, "__dst_r13_gold_done") then
        return
    end
    local world = rawget(G, "TheWorld")
    if world == nil or not world.ismastersim then
        return
    end
    inst.__dst_r13_gold_done = true
    local logfn = rawget(G, "__dst_r13_log")
    if logfn ~= nil then
        logfn("player_spawn via=" .. tostring(via) .. " prefab=" .. tostring(inst.prefab))
    end
    inst:DoTaskInTime(1, function()
        if inst:IsValid() and inst.components ~= nil and inst.components.inventory ~= nil then
            local spawn = rawget(G, "SpawnPrefab")
            local gold = (type(spawn) == "function") and spawn("goldnugget") or nil
            if gold ~= nil then
                inst.components.inventory:GiveItem(gold)
                if inst.components.talker ~= nil then
                    inst.components.talker:Say("DST MOD R13 OK! +1 GOLD")
                end
                if logfn ~= nil then
                    logfn("gold_given=1 via=" .. tostring(via))
                end
            elseif logfn ~= nil then
                logfn("gold_spawn_nil via=" .. tostring(via))
            end
        end
    end)
end

if rawget(env, "AddPlayerPostInit") ~= nil then
    AddPlayerPostInit(function(inst)
        grant_gold(inst, "PlayerPostInit")
    end)
end

if rawget(env, "AddPrefabPostInitAny") ~= nil then
    AddPrefabPostInitAny(function(inst)
        if inst ~= nil and inst.HasTag ~= nil and inst:HasTag("player") then
            grant_gold(inst, "PrefabPostInitAny")
        end
    end)
end
"""


WORKSHOP_LOADER = """-- DST / Switch R15：多工坊 Mod 纯 Lua + LayeredFS 原生资产加载器（strict-safe + 虚拟 require + 私有挂载）
-- 由 build_overlay.py --mode workshop 生成
--
-- 安全保证：
-- 1. 全程 MODS_ENABLED = false，不建 mods/ 目录、不碰 package.assetpath、不污染 ModManager.mods/enabledmods。
-- 2. 所有外部全局访问全部使用 rawget(_G, ...) / rawset(_G, ...)，100% 兼容 strict.lua。
-- 3. 世界生成子 VM（worldgen_main.lua，无 TheNet）直接早退。
-- 4. 前端主菜单 VM（IsInFrontEnd() == true）只刷新主菜单徽章，不运行游戏内 Mod。
-- 5. 游戏内 Mod 通过虚拟 require 与内嵌 modimport 加载子脚本，资产文件平铺在 romfs/images/ 与 romfs/anim/，
--    通过 RegisterPrefabs + LoadPrefabs 预加载、GetPostInitData("MinimapAtlases") 注册小地图图集。

rawset(_G, "MODS_ENABLED", false)
rawset(_G, "DISABLE_MOD_WARNING", true)
rawset(_G, "MODS_ROOT", "mods/")

-- 世界生成 VM（worldgen_main.lua）无 TheNet，直接早退
if rawget(_G, "TheNet") == nil then
    return
end

local DST_VIRTUAL_MODULES = @@VIRTUAL_MODULES@@
local DST_WORKSHOP_MODS = @@WORKSHOP_MODS@@
local DST_BADGE_LABEL = @@BADGE_LABEL@@

local dst_private_mods = {}
local dst_loaded_names = {}
local dst_failed_names = {}
local dst_client_errors = {}
local dst_assets_registered = false
local dst_state = "new"

local function dst_record_err(tag, msg)
    if #dst_client_errors < 4 then
        local short = tostring(msg):gsub("\\r", ""):gsub("\\n.*", "")
        if #short > 95 then short = short:sub(1, 95) .. "..." end
        table.insert(dst_client_errors, tostring(tag) .. ": " .. short)
    end
end

local function gget(k)
    return rawget(_G, k)
end

local _unpack = gget("unpack") or table.unpack

local function dst_vm_tag()
    local fn_fe = gget("IsInFrontEnd")
    local fe = (type(fn_fe) == "function") and (fn_fe() and "fe" or "game") or "unk"
    local net = gget("TheNet")
    local ded = (net ~= nil and type(net.IsDedicated) == "function" and net:IsDedicated()) and "ded" or "cli"
    return fe .. "/" .. ded
end

local function dstlog(msg)
    print("[DST-R15 " .. dst_vm_tag() .. "] " .. tostring(msg))
end

rawset(_G, "__dst_r15_log", dstlog)

local function dst_compile(src, chunkname, env)
    local _loadstring = gget("loadstring")
    local _setfenv = gget("setfenv")
    if type(_loadstring) == "function" then
        local fn, cerr = _loadstring(src, chunkname)
        if fn ~= nil and env ~= nil and type(_setfenv) == "function" then
            _setfenv(fn, env)
        end
        return fn, cerr
    end
    return load(src, chunkname, "t", env)
end

local function dst_stamp_menu()
    local strings = gget("STRINGS")
    if type(strings) ~= "table" then return false end
    local ui = rawget(strings, "UI")
    if type(ui) ~= "table" then return false end
    local ms = rawget(ui, "MAINSCREEN")
    if type(ms) ~= "table" then return false end
    local cur = rawget(ms, "CREATE")
    if type(cur) ~= "string" then return false end
    local base = cur:gsub("%s*%[R1[45][^%]]*%]$", "")
    ms.CREATE = base .. " [" .. DST_BADGE_LABEL .. "]"
    return true
end

local function runmodfn_compatible(fn, mod, modtype)
    return function(...)
        if fn then
            local args = {n = select("#", ...), ...}
            local status, result = xpcall(function()
                return fn(_unpack(args, 1, args.n))
            end, debug.traceback)
            if not status then
                local mname = (type(mod) == "table" and mod.modname) or "workshop"
                dstlog("callback error (" .. tostring(modtype) .. " in " .. tostring(mname) .. "): " .. tostring(result))
            else
                return result
            end
        end
    end
end

local function dst_init_mod_api(env, spec)
    env.postinitfns = {
        PlayerPostInit = {},
        PrefabPostInitAny = {},
        PrefabPostInit = {},
        ComponentPostInit = {},
        StategraphPostInit = {},
        SimPostInit = {},
        GamePostInit = {},
    }
    env.postinitdata = {
        MinimapAtlases = {},
    }
    env.Asset = gget("Asset") or function(atype, file, param)
        return { type = atype, file = file, param = param }
    end
    env.AddMinimapAtlas = function(atlaspath)
        table.insert(env.postinitdata.MinimapAtlases, atlaspath)
    end

    env.GetModConfigData = function(option, _get_local)
        if type(spec.config) == "table" then
            return spec.config[option]
        end
        return nil
    end

    env.modimport = function(path)
        if type(path) ~= "string" then return end
        local norm = path:gsub("\\\\", "/"):gsub("^%./", "")
        if not norm:match("%.lua$") then
            norm = norm .. ".lua"
        end
        local src = spec.files and spec.files[norm]
        if src == nil then
            dstlog("modimport missing in " .. spec.name .. ": " .. norm)
            return
        end
        local fn, cerr = dst_compile(src, "mods/" .. spec.name .. "/" .. norm, env)
        if fn == nil then
            error("modimport compile error (" .. norm .. "): " .. tostring(cerr), 0)
        end
        return fn()
    end

    env.AddPlayerPostInit = function(fn)
        table.insert(env.postinitfns.PlayerPostInit, fn)
    end
    env.AddPrefabPostInitAny = function(fn)
        table.insert(env.postinitfns.PrefabPostInitAny, fn)
    end
    env.AddPrefabPostInit = function(prefab, fn)
        env.postinitfns.PrefabPostInit[prefab] = env.postinitfns.PrefabPostInit[prefab] or {}
        table.insert(env.postinitfns.PrefabPostInit[prefab], fn)
    end
    env.AddWorldPostInit = function(fn)
        env.AddPrefabPostInit("world", fn)
    end
    env.AddComponentPostInit = function(comp, fn)
        env.postinitfns.ComponentPostInit[comp] = env.postinitfns.ComponentPostInit[comp] or {}
        table.insert(env.postinitfns.ComponentPostInit[comp], fn)
    end
    env.AddStategraphPostInit = function(sg, fn)
        env.postinitfns.StategraphPostInit[sg] = env.postinitfns.StategraphPostInit[sg] or {}
        table.insert(env.postinitfns.StategraphPostInit[sg], fn)
    end
    env.AddStategraphActionHandler = function(sg, handler)
        if type(sg) ~= "string" or type(handler) ~= "table" or handler.action == nil then
            return
        end
        env.AddStategraphPostInit(sg, function(sg_inst)
            if type(sg_inst) == "table" and type(sg_inst.actionhandlers) == "table" then
                sg_inst.actionhandlers[handler.action] = handler
            end
        end)
    end
    env.AddSimPostInit = function(fn)
        table.insert(env.postinitfns.SimPostInit, fn)
    end
    env.AddGamePostInit = function(fn)
        table.insert(env.postinitfns.GamePostInit, fn)
    end

    local function wrap_ctor(cls, label, postfn)
        if type(cls) ~= "table" or type(cls._ctor) ~= "function" then
            dstlog("ClassPostConstruct skipped (" .. tostring(label) .. "): no _ctor")
            return
        end
        local old_ctor = cls._ctor
        cls._ctor = function(self, ...)
            local args = {n = select("#", ...), ...}
            old_ctor(self, _unpack(args, 1, args.n))
            local ok_p, err_p = xpcall(function()
                postfn(self, _unpack(args, 1, args.n))
            end, debug.traceback)
            if not ok_p then
                dstlog("ClassPostConstruct error (" .. tostring(label) .. " in " .. spec.name .. "): " .. tostring(err_p))
                dst_record_err(spec.short .. ":" .. tostring(label), err_p)
            end
        end
    end

    env.AddClassPostConstruct = function(classdef, postfn)
        local ok_r, cls = pcall(require, classdef)
        if ok_r then
            wrap_ctor(cls, classdef, postfn)
        else
            dstlog("AddClassPostConstruct require failed (" .. tostring(classdef) .. "): " .. tostring(cls))
        end
    end

    env.AddGlobalClassPostConstruct = function(pkg, classname, postfn)
        local ok_r, ret = pcall(require, pkg)
        local cls = gget(classname)
        if type(cls) ~= "table" and ok_r and type(ret) == "table" then
            cls = ret
        end
        wrap_ctor(cls, pkg .. ":" .. tostring(classname), postfn)
    end

    -- 桥接 RPC 与命令注册（安全判空）
    local real_add_rpc = gget("AddModRPCHandler")
    env.AddModRPCHandler = function(ns, name, fn)
        if type(real_add_rpc) == "function" then
            return real_add_rpc(ns, name, function(...)
                local args = {n = select("#", ...), ...}
                local ok_rpc, res_rpc = xpcall(function()
                    return fn(_unpack(args, 1, args.n))
                end, debug.traceback)
                if not ok_rpc then
                    dstlog("ModRPC error (" .. tostring(ns) .. "." .. tostring(name) .. "): " .. tostring(res_rpc))
                else
                    return res_rpc
                end
            end)
        end
    end
    local real_add_crpc = gget("AddClientModRPCHandler")
    env.AddClientModRPCHandler = function(ns, name, fn)
        if type(real_add_crpc) == "function" then
            return real_add_crpc(ns, name, function(...)
                local args = {n = select("#", ...), ...}
                local ok_rpc, res_rpc = xpcall(function()
                    return fn(_unpack(args, 1, args.n))
                end, debug.traceback)
                if not ok_rpc then
                    dstlog("ClientModRPC error (" .. tostring(ns) .. "." .. tostring(name) .. "): " .. tostring(res_rpc))
                else
                    return res_rpc
                end
            end)
        end
    end
    env.SendModRPCToServer = gget("SendModRPCToServer")
    env.SendModRPCToClient = gget("SendModRPCToClient")
    env.GetModRPC = gget("GetModRPC")
    env.GetClientModRPC = gget("GetClientModRPC")
    env.MOD_RPC = gget("MOD_RPC")
    env.CLIENT_MOD_RPC = gget("CLIENT_MOD_RPC")
    env.AddUserCommand = gget("AddUserCommand")
    env.COMMAND_PERMISSION = gget("COMMAND_PERMISSION")
end

local function dst_load_one_mod(spec)
    local env = {
        GLOBAL = _G,
        modname = spec.name,
        modinfo = spec.modinfo or { name = spec.name, version = spec.version or "1.0" },
        MODROOT = "mods/" .. spec.name .. "/",
        print = print, pairs = pairs, ipairs = ipairs, next = next,
        math = math, table = table, string = string, type = type,
        tostring = tostring, tonumber = tonumber, select = select,
        unpack = _unpack,
        require = require, pcall = pcall, xpcall = xpcall,
        setmetatable = setmetatable, getmetatable = getmetatable,
        rawget = rawget, rawset = rawset, error = error, assert = assert,
        debug = debug,
        Class = gget("Class"),
        TUNING = gget("TUNING"),
        STRINGS = gget("STRINGS"),
        TheNet = gget("TheNet"),
        TheSim = gget("TheSim"),
        AllPlayers = gget("AllPlayers"),
        LEVELCATEGORY = gget("LEVELCATEGORY"),
        GROUND = gget("GROUND"),
        WORLD_TILES = gget("WORLD_TILES"),
        LOCKS = gget("LOCKS"),
        KEYS = gget("KEYS"),
        LEVELTYPE = gget("LEVELTYPE"),
    }
    env.env = env
    dst_init_mod_api(env, spec)

    local fn, cerr = dst_compile(spec.modmain, "mods/" .. spec.name .. "/modmain.lua", env)
    if fn == nil then
        dstlog("compile error in " .. spec.name .. ": " .. tostring(cerr))
        table.insert(dst_failed_names, spec.short .. ":compile")
        dst_record_err(spec.short .. ":compile", cerr)
        return false
    end
    local ok_run, err_run = xpcall(fn, debug.traceback)
    if not ok_run then
        dstlog("modmain error in " .. spec.name .. ": " .. tostring(err_run))
        table.insert(dst_failed_names, spec.short .. ":run")
        dst_record_err(spec.short .. ":run", err_run)
        return false
    end
    table.insert(dst_private_mods, env)
    table.insert(dst_loaded_names, spec.short)
    dstlog("loaded mod: " .. spec.name)
    return true
end

local function dst_register_assets_and_prefabs()
    if dst_assets_registered then
        return
    end
    local net = gget("TheNet")
    local is_dedicated = (net ~= nil and type(net.IsDedicated) == "function" and net:IsDedicated()) or false

    local all_assets = {}
    local prefab_files = {}
    for _, mod in ipairs(dst_private_mods) do
        if not is_dedicated then
            local assets = rawget(mod, "Assets")
            if type(assets) == "table" then
                for _, a in ipairs(assets) do
                    table.insert(all_assets, a)
                end
            end
        end
        local pfiles = rawget(mod, "PrefabFiles")
        if type(pfiles) == "table" then
            for _, pf in ipairs(pfiles) do
                table.insert(prefab_files, pf)
            end
        end
    end

    local Prefab_fn = gget("Prefab")
    local RegisterPrefabs_fn = gget("RegisterPrefabs")
    local TheSim_obj = gget("TheSim")
    local to_load = {}

    if type(Prefab_fn) == "function" and type(RegisterPrefabs_fn) == "function" then
        if not is_dedicated and #all_assets > 0 then
            local ok_reg, err_reg = pcall(RegisterPrefabs_fn, Prefab_fn("MOD_R15_ASSETS", nil, all_assets))
            if ok_reg then
                table.insert(to_load, "MOD_R15_ASSETS")
                dstlog("registered MOD_R15_ASSETS count=" .. tostring(#all_assets))
            else
                dstlog("RegisterPrefabs MOD_R15_ASSETS failed: " .. tostring(err_reg))
            end
        end
        for _, pf in ipairs(prefab_files) do
            local ok_req, p_res = pcall(require, "prefabs/" .. tostring(pf))
            if ok_req and p_res ~= nil then
                local ok_p, err_p = pcall(RegisterPrefabs_fn, p_res)
                if ok_p then
                    table.insert(to_load, pf)
                else
                    dstlog("RegisterPrefabs " .. tostring(pf) .. " failed: " .. tostring(err_p))
                end
            end
        end
    end

    if #to_load > 0 and TheSim_obj ~= nil and type(TheSim_obj.LoadPrefabs) == "function" then
        local ok_lp, err_lp = pcall(TheSim_obj.LoadPrefabs, TheSim_obj, to_load)
        if not ok_lp then
            dstlog("TheSim:LoadPrefabs failed: " .. tostring(err_lp))
        end
    end
    dst_assets_registered = true
end

local function dst_append_private_data(ret, ftype, id)
    for _, mod in ipairs(dst_private_mods) do
        local pid = rawget(mod, "postinitdata")
        if type(pid) == "table" and pid[ftype] ~= nil then
            local moddata = (id ~= nil) and pid[ftype][id] or pid[ftype]
            if moddata ~= nil then
                if type(moddata) ~= "table" or next(moddata) ~= nil then
                    table.insert(ret, moddata)
                end
            end
        end
    end
    return ret
end

local function dst_install_all(trigger)
    if dst_state == "done" then
        dst_stamp_menu()
        return true
    end

    local fn_fe = gget("IsInFrontEnd")
    local isfrontend = (type(fn_fe) == "function") and fn_fe() or false
    if isfrontend then
        -- 主菜单前端只打状态徽章，绝不运行游戏内 Mod
        dst_state = "frontend"
        dst_stamp_menu()
        return true
    end

    local net = gget("TheNet")
    local is_dedicated = (net ~= nil and type(net.IsDedicated) == "function" and net:IsDedicated()) or false

    dst_state = "done"
    for _, spec in ipairs(DST_WORKSHOP_MODS) do
        if spec.client_only and is_dedicated then
            dstlog("skip client-only mod on dedicated server: " .. spec.name)
        else
            dst_load_one_mod(spec)
        end
    end

    -- 注意：不在这里（LoadMods 阶段）抢跑调用 TheSim:LoadPrefabs，
    -- 留给 ModManager:RegisterPrefabs() 在引擎就绪后再加载客户端资产。

    -- 注册一条进世界后 2 秒的轻量喊话反馈，方便直接确认哪几个 Mod 加载成功
    local summary = "R17 OK(" .. tostring(#dst_loaded_names) .. "): " .. table.concat(dst_loaded_names, ",")
    if #dst_failed_names > 0 then
        summary = summary .. " | ERR: " .. table.concat(dst_failed_names, ",")
    end
    -- 仅在客户端真的发生 Mod 错误时，在屏幕左上角显示一行紧凑诊断文字，正常时完全隐身
    if not is_dedicated then
        local ok_c, ControlsCls = pcall(require, "widgets/controls")
        local ok_t, TextCls = pcall(require, "widgets/text")
        if ok_c and ok_t and type(ControlsCls) == "table" and type(ControlsCls._ctor) == "function" then
            local orig_c_ctor = ControlsCls._ctor
            ControlsCls._ctor = function(self, ...)
                local args = {n = select("#", ...), ...}
                orig_c_ctor(self, _unpack(args, 1, args.n))
                if self.owner ~= nil and type(self.owner.DoTaskInTime) == "function" then
                    self.owner:DoTaskInTime(2, function()
                        if #dst_client_errors > 0 and self.topleft_root ~= nil then
                            local font = gget("BODYTEXTFONT") or gget("TALKINGFONT")
                            if font ~= nil then
                                local ok_w, txt = pcall(TextCls, font, 20)
                                if ok_w and txt ~= nil then
                                    self.topleft_root:AddChild(txt)
                                    txt:SetPosition(420, -45, 0)
                                    txt:SetColour(1, 0.9, 0.2, 1)
                                    txt:SetString("CLI ERR: " .. table.concat(dst_client_errors, " | "))
                                end
                            end
                        end
                    end)
                end
            end
        end
    end
    local status_env = {
        modname = "dst-r15-status",
        postinitfns = {
            PrefabPostInit = {
                world = {
                    function(world_inst)
                        -- 注意：不在 Switch 上主动调 TheSim:LoadPrefabs({"MOD_R15_ASSETS"})，
                        -- 避免裸路径进 fopen 触发 2002-6065 (nn::fs::ResultInvalidMountName)
                        if world_inst ~= nil and world_inst.minimap ~= nil and world_inst.minimap.MiniMap ~= nil then
                            local resolve = gget("resolvefilepath")
                            local all_atlases = dst_append_private_data({}, "MinimapAtlases")
                            for _, atlases in ipairs(all_atlases) do
                                if type(atlases) == "table" then
                                    for _, ap in ipairs(atlases) do
                                        local resolved = (type(resolve) == "function") and resolve(ap) or ap
                                        pcall(world_inst.minimap.MiniMap.AddAtlas, world_inst.minimap.MiniMap, resolved)
                                    end
                                end
                            end
                        end
                    end
                }
            },
            PlayerPostInit = {
                function(inst)
                    if inst == nil or rawget(inst, "__dst_r15_announced") then return end
                    local world = gget("TheWorld")
                    if world == nil or not world.ismastersim then return end
                    inst.__dst_r15_announced = true
                    inst:DoTaskInTime(2, function()
                        if inst:IsValid() and inst.components ~= nil and inst.components.talker ~= nil then
                            inst.components.talker:Say(summary)
                        end
                    end)
                end
            }
        }
    }
    table.insert(dst_private_mods, status_env)
    dstlog("install complete trigger=" .. tostring(trigger) .. " " .. summary)
    return true
end

local function dst_append_private_fns(ret, ftype, id)
    for _, mod in ipairs(dst_private_mods) do
        local pif = mod.postinitfns
        if type(pif) == "table" and pif[ftype] ~= nil then
            local modfns = (id ~= nil) and pif[ftype][id] or pif[ftype]
            if type(modfns) == "table" then
                for _, modfn in ipairs(modfns) do
                    table.insert(ret, runmodfn_compatible(modfn, mod, ftype))
                end
            end
        end
    end
    return ret
end

local function dst_hook_modmanager()
    local mm = gget("ModManager")
    if type(mm) ~= "table" or rawget(mm, "__dst_r14_hooked") then
        return
    end
    mm.__dst_r14_hooked = true

    if type(mm.LoadMods) == "function" then
        local orig_load = mm.LoadMods
        mm.LoadMods = function(self, ...)
            local res = orig_load(self, ...)
            pcall(dst_install_all, "LoadMods")
            return res
        end
    end

    if type(mm.GetPostInitFns) == "function" then
        local orig_get = mm.GetPostInitFns
        mm.GetPostInitFns = function(self, ftype, id, ...)
            if dst_state == "new" then
                pcall(dst_install_all, "GetPostInitFns:" .. tostring(ftype))
            end
            local ret = orig_get(self, ftype, id, ...)
            if type(ret) ~= "table" then
                ret = {}
            end
            return dst_append_private_fns(ret, ftype, id)
        end
    end

    if type(mm.GetPostInitData) == "function" then
        local orig_data = mm.GetPostInitData
        mm.GetPostInitData = function(self, ftype, id, ...)
            if dst_state == "new" then
                pcall(dst_install_all, "GetPostInitData:" .. tostring(ftype))
            end
            local ret = orig_data(self, ftype, id, ...)
            if type(ret) ~= "table" then
                ret = {}
            end
            return dst_append_private_data(ret, ftype, id)
        end
    end

    if type(mm.RegisterPrefabs) == "function" then
        local orig_reg = mm.RegisterPrefabs
        mm.RegisterPrefabs = function(self, ...)
            local res = orig_reg(self, ...)
            if dst_state == "new" then
                pcall(dst_install_all, "RegisterPrefabs")
            end
            if dst_state == "done" then
                pcall(dst_register_assets_and_prefabs)
            end
            return res
        end
    end
end

local function dst_hook_mainscreen_offline(mod)
    if type(mod) ~= "table" or type(mod.OnLoginButton) ~= "function" or rawget(mod, "__dst_offline_hooked") ~= nil then
        return
    end
    mod.__dst_offline_hooked = true
    local orig_login = mod.OnLoginButton
    mod.OnLoginButton = function(self, push_mp_main_screen)
        local fe = gget("TheFrontEnd")
        local net = gget("TheNet")
        local ok_mp, MPMainScreen = pcall(require, "screens/redux/multiplayermainscreen")
        if not ok_mp or type(MPMainScreen) ~= "table" or fe == nil or net == nil then
            return orig_login(self, push_mp_main_screen)
        end
        if type(fe.SetOfflineMode) == "function" then
            pcall(fe.SetOfflineMode, fe, true)
        end
        local cache_fn = gget("CacheCurrentVanityItems")
        if type(cache_fn) == "function" then
            pcall(cache_fn, self.profile)
        end
        if type(net.NotifyAuthenticationFailure) == "function" then
            pcall(net.NotifyAuthenticationFailure, net)
        end
        if self.play_button ~= nil and type(self.play_button.Disable) == "function" then
            self.play_button:Disable()
        end
        if self.exit_button ~= nil and type(self.exit_button.Disable) == "function" then
            self.exit_button:Disable()
        end
        if push_mp_main_screen ~= false then
            local function session_mapping_cb(data)
                fe:FadeToScreen(self, function()
                    return MPMainScreen(self, self.profile, true, data)
                end, function(new_screen)
                    if new_screen ~= nil and type(new_screen.FinishedFadeIn) == "function" then
                        new_screen:FinishedFadeIn()
                    end
                end, "swipe")
            end
            if type(net.DeserializeAllLocalUserSessions) == "function" then
                if not net:DeserializeAllLocalUserSessions(session_mapping_cb) then
                    session_mapping_cb()
                end
            else
                session_mapping_cb()
            end
        elseif type(fe.Fade) == "function" then
            local fade_out = gget("FADE_OUT")
            local fade_in = gget("FADE_IN")
            if fade_out ~= nil and fade_in ~= nil then
                fe:Fade(fade_out, 0.2, function()
                    fe:Fade(fade_in, 0.2, nil, nil, nil, "alpha")
                end, nil, nil, "alpha")
            end
        end
        dstlog("bypassed online auth -> direct offline mode")
    end
end

-- 虚拟 require 拦截：优先提供打包进来的 scripts/* 模块（不碰文件系统与 package.path）
if type(require) == "function" then
    local orig_require = require
    require = function(name, ...)
        if type(name) == "string" then
            local norm = name:gsub("\\\\", "/"):gsub("%.lua$", "")
            local loaded = package.loaded[norm]
            if loaded ~= nil then
                return loaded
            end
            local vsrc = DST_VIRTUAL_MODULES[norm]
            if vsrc ~= nil then
                local fn, cerr = dst_compile(vsrc, "scripts/" .. norm .. ".lua", _G)
                if fn == nil then
                    error("DST virtual module compile error (" .. norm .. "): " .. tostring(cerr), 0)
                end
                local res = fn(norm)
                if res == nil then res = true end
                package.loaded[norm] = res
                package.loaded[name] = res
                return res
            end
        end

        local ret = orig_require(name, ...)
        if name == "mods" then
            dst_hook_modmanager()
        elseif type(name) == "string" and (name == "screens/redux/mainscreen" or name == "screens/mainscreen") then
            dst_hook_mainscreen_offline(ret)
        elseif name == "strings" or (type(name) == "string" and name:find("multiplayermainscreen", 1, true)) then
            dst_hook_modmanager()
            dst_stamp_menu()
        end
        return ret
    end
end

dstlog("R14 workshop loader armed")
dst_hook_modmanager()
"""


def lua_long_string(text):
    """把一段 Lua 源码包成长括号字符串，自动挑不冲突的等号层数。"""
    clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    level = 0
    while True:
        close = "]" + "=" * level + "]"
        if close not in clean:
            return "[" + "=" * level + "[\n" + clean + close
        level += 1


def lua_literal(val):
    """把 Python 基础值序列化为 Lua 字面量。"""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return repr(val)
    if isinstance(val, str):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    if isinstance(val, dict):
        items = [f"[{lua_literal(k)}] = {lua_literal(v)}" for k, v in val.items()]
        return "{ " + ", ".join(items) + " }"
    raise TypeError(f"Unsupported Lua literal type: {type(val)}")


WORKSHOP_PRESETS = {
    "11": {
        "dir": "11_IncreasedStackSize_374550642",
        "short": "Stack99",
        "version": "2.3",
        "client_only": False,
        "config": {
            "STACK_SIZE_LARGEITEM": 99,
            "STACK_SIZE_MEDITEM": 99,
            "STACK_SIZE_SMALLITEM": 99,
            "STACK_SIZE_TINYITEM": 99,
            "STACK_SIZE_PELLET": 250,
            "FORCE_STACKSIZES": True,
        },
        "include_files": [],
    },
    "13": {
        "dir": "13_MinimapHUD_345692228",
        "short": "Minimap",
        "version": "1.0.9",
        "client_only": True,
        "config": {
            "Minimap Size": 0.225,
            "Ultrawide": 1.0,
            "Position": "top_right",
            "Horizontal Margin": 280,
            "Vertical Margin": 25,
            "Updates Per Second": 0.1,
        },
        "include_files": [],
    },
    "08": {
        "dir": "08_Tips_1898292532",
        "short": "Tips",
        "version": "1.6.6",
        "client_only": False,
        "config": {
            "tips_method": 1,
            "hound": True,
            "prime_mate": True,
            "deerclops": True,
            "antlion": True,
            "bearger": True,
            "klaus_sack": False,
            "malbatross": False,
            "toadstool": False,
            "crabking": False,
            "dragonfly": True,
            "atrium_gate": False,
            "beequeenhive": False,
            "lunarrift_portal": True,
            "daywalker": False,
            "daywalker2": False,
            "wagboss_robot": False,
        },
        "include_files": ["common.lua", "client.lua"],
    },
    "01": {
        "dir": "01_ShowMe_666155465",
        "short": "ShowMe",
        "version": "0.58",
        "client_only": False,
        "config": {
            "lang": "chs",
            "food_style": 1,
            "food_order": 1,
            "food_estimation": 1,
            "show_food_units": 1,
            "show_uses": 1,
            "display_hp": 1,
            "chestR": 0.3,
            "chestG": 1,
            "chestB": 1,
        },
        "include_files": ["showme_chs.lua"],
        "asset_dirs": [],
    },
    "12": {
        "dir": "12_FastTravel_458587300",
        "short": "FastTravel",
        "version": "1.1.0",
        "client_only": False,
        "config": {
            "Travel_Cost": 32,
            "Ownership": False,
        },
        "include_files": [],
        "asset_dirs": [],
    },
    "02": {
        "dir": "02_CombinedStatus_376333686",
        "short": "Status",
        "version": "1.9.8",
        "client_only": True,
        "config": {
            "SHOWTEMPERATURE": True,
            "SHOWWORLDTEMP": False,
            "SHOWTEMPBADGES": True,
            "UNIT": "T",
            "SHOWWANINGMOON": True,
            "SHOWMOON": 2,
            "SHOWNEXTFULLMOON": True,
            "FLIPMOON": False,
            "SEASONOPTIONS": "Clock",
            "SHOWNAUGHTINESS": False,
            "SHOWBEAVERNESS": True,
            "HIDECAVECLOCK": False,
            "SHOWSTATNUMBERS": True,
            "SHOWMAXONNUMBERS": True,
            "SHOWCLOCKTEXT": True,
            "HUDSCALEFACTOR": 100,
        },
        "include_files": [],
        "asset_dirs": ["images", "anim"],
    },
    "05": {
        "dir": "05_WormholeMarks_362175979",
        "short": "Wormhole",
        "version": "1.4.5",
        "client_only": False,
        "config": {},
        "include_files": [],
        "asset_dirs": ["images"],
    },
    "07": {
        "dir": "07_CraftPot_727774324",
        "short": "CraftPot",
        "version": "0.15.0",
        "client_only": True,
        "config": {
            "lock_uncooked": False,
            "invert_controller": False,
            "has_popup": True,
        },
        "include_files": [],
        "asset_dirs": ["images"],
    },
    "10": {
        "dir": "10_ExtraEquipSlots_375850593",
        "short": "5Slots",
        "version": "1.8.0",
        "client_only": False,
        "config": {},
        "include_files": [],
        "asset_dirs": ["images"],
    },
    "15": {
        "dir": "15_45InventorySlots_3075429483",
        "short": "45Slots",
        "version": "1.1.5.2b",
        "client_only": False,
        "config": {
            "ENABLEBACKPACK": False,
            "INVENTORYSIZE": 45,
            "MOREEQUIPSLOTS": True,
            "INITIALSLOT": False,
            "ENABLEINTERSEP": 7,
        },
        "include_files": [],
        "asset_dirs": ["images"],
    },
    "16": {
        "dir": "16_QuickWork_1200745268",
        "short": "QuickWork",
        "version": "2.2.1",
        "client_only": False,
        "config": {
            "Pick": True,
            "BuildRepair": True,
            "HSHU": False,
            "Farming": True,
            "RapidGrowth": 999,
            "Animal": True,
            "Others": False,
            "ChopTimes": 0.25,
            "MineTimes": 0.25,
            "Cooking": True,
            "CookingTime": 999,
            "FishTime": 999,
            "DryTime": 999,
        },
        "include_files": [],
        "asset_dirs": [],
    },
    "17": {
        "dir": "17_SwitchLiteStatus",
        "short": "LiteStatus",
        "version": "1.0.0",
        "client_only": True,
        "config": {},
        "include_files": [],
        "asset_dirs": [],
        "inline_modmain": r"""-- Switch 专用纯 Lua 精简综合状态（零贴图、零 fopen、零 KnownModIndex）
local G = GLOBAL
local Text = require("widgets/text")

local SEASON_CN = {
    autumn = "秋",
    winter = "冬",
    spring = "春",
    summer = "夏",
}

-- 1. 三维徽章下方常驻显示具体数字（不再需要悬停才显示）
AddClassPostConstruct("widgets/badge", function(self)
    if self.num ~= nil then
        self.num:SetSize(26)
        self.num:SetPosition(0, -34, 0)
        self.num:MoveToFront()
        self.num:Show()
    end
    local orig_lose = self.OnLoseFocus
    self.OnLoseFocus = function(s, ...)
        if type(orig_lose) == "function" then
            orig_lose(s, ...)
        end
        if s.num ~= nil then
            s.num:Show()
        end
    end
end)

-- 2. 右上角状态区下方增加纯文字「体温 + 季节剩余天数」面板
AddClassPostConstruct("widgets/statusdisplays", function(self)
    local orig_hide = self.HideStatusNumbers
    self.HideStatusNumbers = function(s, ...)
        if type(orig_hide) == "function" then
            orig_hide(s, ...)
        end
        for _, key in ipairs({ "heart", "stomach", "brain", "moisturemeter", "inspirationbadge" }) do
            local b = rawget(s, key)
            if b ~= nil and b.num ~= nil then
                b.num:Show()
            end
        end
    end

    local font = rawget(G, "BODYTEXTFONT") or rawget(G, "NUMBERFONT") or rawget(G, "TALKINGFONT")
    if font == nil then return end

    self._dst_temp_txt = self:AddChild(Text(font, 24))
    self._dst_temp_txt:SetPosition(0, -175, 0)
    self._dst_temp_txt:SetColour(1, 1, 1, 1)

    self._dst_season_txt = self:AddChild(Text(font, 22))
    self._dst_season_txt:SetPosition(0, -203, 0)
    self._dst_season_txt:SetColour(1, 0.92, 0.65, 1)

    local function RefreshLiteStatus()
        if self.owner == nil or not self.owner:IsValid() then return end
        local temp = nil
        if type(self.owner.GetTemperature) == "function" then
            temp = self.owner:GetTemperature()
        end
        if type(temp) == "number" then
            local t = math.floor(temp + 0.5)
            self._dst_temp_txt:SetString("体温: " .. tostring(t) .. "°")
            if t <= 10 then
                self._dst_temp_txt:SetColour(0.45, 0.82, 1, 1)
            elseif t >= 60 then
                self._dst_temp_txt:SetColour(1, 0.38, 0.32, 1)
            else
                self._dst_temp_txt:SetColour(1, 1, 1, 1)
            end
        end
        local world = rawget(G, "TheWorld")
        if world ~= nil and world.state ~= nil then
            local sname = SEASON_CN[world.state.season] or tostring(world.state.season or "")
            local rem = world.state.remainingdaysinseason
            if type(rem) == "number" then
                self._dst_season_txt:SetString(sname .. "季 剩" .. tostring(math.ceil(rem)) .. "天")
            elseif sname ~= "" then
                self._dst_season_txt:SetString(sname .. "季")
            end
        end
    end

    RefreshLiteStatus()
    if self.inst ~= nil and type(self.inst.DoPeriodicTask) == "function" then
        self.inst:DoPeriodicTask(0.5, RefreshLiteStatus)
    end
end)
""",
    },
    "18": {
        "dir": "18_SwitchLiteHP",
        "short": "LiteHP",
        "version": "1.0.0",
        "client_only": False,
        "config": {},
        "include_files": [],
        "asset_dirs": [],
        "inline_modmain": r"""-- Switch 专用纯 Lua 简易生物血条（零 io.open、零贴图，仅用原生 Label + ClientModRPC）
local G = GLOBAL

local function FormatBar(cur, max)
    if max <= 0 then return "" end
    local ratio = math.max(0, math.min(1, cur / max))
    local filled = math.floor(ratio * 10 + 0.5)
    local bar = "[" .. string.rep("=", filled) .. string.rep("-", 10 - filled) .. "]"
    return bar .. " " .. tostring(cur) .. "/" .. tostring(max)
end

-- 客户端接收血量更新并在生物头顶绘制彩色血条，脱战 8 秒或死亡自动隐藏
AddClientModRPCHandler("SwitchLiteHP", "Sync", function(inst, cur, max)
    if inst == nil or not inst:IsValid() or inst.entity == nil then
        return
    end
    cur = tonumber(cur) or 0
    max = tonumber(max) or 0
    local lbl = inst.Label
    if cur <= 0 or max <= 0 then
        if lbl ~= nil then
            lbl:Enable(false)
        end
        return
    end
    if lbl == nil then
        lbl = inst.entity:AddLabel()
        local font = rawget(G, "BODYTEXTFONT") or rawget(G, "TALKINGFONT") or rawget(G, "NUMBERFONT")
        if font ~= nil then
            lbl:SetFont(font)
        end
        lbl:SetFontSize(22)
        lbl:SetWorldOffset(0, 2.8, 0)
    end
    local ratio = cur / max
    if ratio > 0.5 then
        lbl:SetColour(0.35, 0.95, 0.42)
    elseif ratio > 0.25 then
        lbl:SetColour(1.0, 0.85, 0.25)
    else
        lbl:SetColour(1.0, 0.30, 0.25)
    end
    lbl:SetText(FormatBar(cur, max))
    lbl:Enable(true)

    if inst._dst_hp_hide_task ~= nil then
        inst._dst_hp_hide_task:Cancel()
        inst._dst_hp_hide_task = nil
    end
    if type(inst.DoTaskInTime) == "function" then
        inst._dst_hp_hide_task = inst:DoTaskInTime(8, function(e)
            if e ~= nil and e:IsValid() and e.Label ~= nil then
                e.Label:Enable(false)
            end
            if e ~= nil then e._dst_hp_hide_task = nil end
        end)
    end
end)

-- 服务端监听非玩家战斗生物的血量变化并同步给客户端
AddComponentPostInit("health", function(self, inst)
    if inst == nil then return end
    inst:ListenForEvent("healthdelta", function(ent)
        local world = rawget(G, "TheWorld")
        if world == nil or not world.ismastersim then return end
        if ent == nil or not ent:IsValid() or ent.Network == nil then return end
        if ent:HasTag("player") or ent:HasTag("wall") then return end
        if ent.components == nil or ent.components.combat == nil or ent.components.health == nil then return end
        local cur = math.max(0, math.ceil(ent.components.health.currenthealth or 0))
        local max = math.max(1, math.ceil(ent.components.health.maxhealth or 1))
        local cmr = rawget(G, "CLIENT_MOD_RPC")
        local send_cli = rawget(G, "SendModRPCToClient")
        local rpc_ns = cmr and cmr.SwitchLiteHP
        if rpc_ns ~= nil and rpc_ns.Sync ~= nil and type(send_cli) == "function" then
            send_cli(rpc_ns.Sync, nil, ent, cur, max)
        end
    end)
end)
""",
    },
}


SHOWME_CONTROLLER_HOVER_PATCH = """\t\t\t\telse
\t\t\t\t\ttarget = _G.TheInput:GetWorldEntityUnderMouse()
\t\t\t\t\tif target == nil and hoverer.owner ~= nil and hoverer.owner.components ~= nil and hoverer.owner.components.playercontroller ~= nil then
\t\t\t\t\t\tlocal pc = hoverer.owner.components.playercontroller
\t\t\t\t\t\ttarget = (pc.GetControllerTarget ~= nil and pc:GetControllerTarget()) or (pc.GetControllerAttackTarget ~= nil and pc:GetControllerAttackTarget())
\t\t\t\t\tend
\t\t\t\tend"""

SHOWME_CONTROLLER_INV_PATCH = """
		-- Switch 手柄背包栏 ShowMe 适配：选中物品栏格子时把 ShowMe 中文数值显示在 actionstringbody 下方
		AddClassPostConstruct("widgets/inventorybar", function(inv)
			if type(inv.UpdateCursorText) ~= "function" then return end
			local orig_update = inv.UpdateCursorText
			local inv_save_target = nil
			local inv_last_req = 0
			inv.UpdateCursorText = function(self, ...)
				local res = orig_update(self, ...)
				local item = (type(self.GetCursorItem) == "function") and self:GetCursorItem() or nil
				if item ~= nil and self.actionstringbody ~= nil and type(self.actionstringbody.GetString) == "function" then
					-- 清理 Switch 手柄原版里无效的「未知 查看」「-没有绑定- 丢弃」等提示行
					local cur_body = self.actionstringbody:GetString() or ""
					local clean_lines = {}
					for line in (cur_body .. "\\n"):gmatch("(.-)\\n") do
						if line ~= "" and not line:find("没有绑定", 1, true) and not line:find("NOT BOUND", 1, true) and not line:find("未知", 1, true) then
							table.insert(clean_lines, line)
						end
					end
					local raw_hint = CheckUserHint(item)
					if raw_hint ~= "" then
						local parts = UnpackData(raw_hint, "\\2")
						for _, v in ipairs(parts) do
							if v ~= "" then
								local param_str = v:sub(2)
								local data = { param = UnpackData(param_str, ","), param_str = param_str }
								local my_s = MY_STRINGS[decodeFirstSymbol(v:sub(1, 1))]
								if my_s ~= nil then
									data.data = MY_DATA[my_s.key]
								end
								local out_line = nil
								if data.data ~= nil then
									if data.data.hidden == nil then
										out_line = data.data.fn ~= nil and data.data.fn(data) or DefaultDisplayFn(data)
									end
								else
									out_line = DefaultDisplayFn(data)
								end
								if out_line ~= nil and out_line ~= "" then
									local dup = false
									for _, existing in ipairs(clean_lines) do
										if existing == out_line then dup = true; break end
									end
									if not dup then
										table.insert(clean_lines, out_line)
									end
								end
							end
						end
					end
					local final_body = table.concat(clean_lines, "\\n")
					if final_body ~= cur_body then
						self.actionstringbody:SetString(final_body)
					end
					-- 不动外层 actionstring 坐标（避免和引擎 OnUpdate 抢位置造成抖动），
					-- 仅按实际渲染高度精确定位内部 body 与 title，彻底零跳动、零压格
					if type(self.actionstringbody.GetRegionSize) == "function" then
						local _, bh = self.actionstringbody:GetRegionSize()
						bh = bh or 0
						local th = 0
						if self.actionstringtitle ~= nil and type(self.actionstringtitle.GetRegionSize) == "function" then
							local _, h_t = self.actionstringtitle:GetRegionSize()
							th = h_t or 0
						end
						local y_pad = 36
						self.actionstringbody:SetPosition(0, y_pad + bh * 0.5, 0)
						if self.actionstringtitle ~= nil then
							self.actionstringtitle:SetPosition(0, y_pad + bh + th * 0.5 + 6, 0)
						end
					end
					if item ~= inv_save_target or inv_last_req + 1 < GetTime() then
						inv_save_target = item
						inv_last_req = GetTime()
						SendModRPCToServer(MOD_RPC.ShowMeSHint.Hint, item.GUID, item)
					end
				end
				return res
			end
		end)
"""


def patch_virtual_module(mod_key, src):
    """修补虚拟 require 模块中依赖 KnownModIndex / 全局 GetModConfigData / 超长 Switch 存档路径的调用。"""
    if mod_key == "components/wormhole_marks":
        norm = src.replace("\r\n", "\n")
        target = (
            'local modname = KnownModIndex:GetModActualName("Wormhole Marks")\n'
            'local fow_setting = GetModConfigData("Draw over FoW", modname)'
        )
        if target in norm:
            norm = norm.replace(target, 'local fow_setting = "enabled"', 1)
        return norm
    if mod_key == "components/knownfoods":
        norm = src.replace("\r\n", "\n")
        # Switch save:/ 单文件名上限极短，CraftPot 拼接 session+userid+knownfoods_data 会触发 2002-6003 (ResultTooLongPath)
        # 改为纯内存模式（lock_uncooked=false 时本就无需落盘）
        norm = norm.replace(
            '    self._name = "craftpot_"..(TheNet:GetSessionIdentifier() or "INVALID_SESSION").."_"..(TheNet:GetUserID() or "INVALID_USERID").."_knownfoods_data"\n'
            '    self:OnLoad()',
            '    self._name = "craftpot_kf"',
            1,
        ).replace(
            '    TheSim:SetPersistentString(self._name, str, true)',
            '    -- Switch 禁用超长持久化写盘，避免 2002-6003 (ResultTooLongPath)',
            1,
        ).replace(
            '    TheSim:GetPersistentString(self._name, function(success, strdata)\n'
            '      if success then\n'
            '        data = json.decode(strdata)\n'
            '      end\n'
            '    end)',
            '    -- Switch 纯内存模式，跳过持久化读盘',
            1,
        )
        return norm
    if mod_key == "widgets/minibadge":
        norm = src.replace("\r\n", "\n")
        if 'require "widgets/image"' not in norm and "require('widgets/image')" not in norm:
            norm = 'local Image = require "widgets/image"\n' + norm
        return norm
    return src


def patch_workshop_modmain(key, src):
    """按需为 Switch 手柄与现代版服务端打轻量无侵入补丁（不修改 workshop-mods/ 原文件）。"""
    if key == "01":
        norm = src.replace("\r\n", "\n")
        target_hover = "\t\t\t\telse\n\t\t\t\t\ttarget = _G.TheInput:GetWorldEntityUnderMouse()\n\t\t\t\tend"
        if target_hover in norm:
            norm = norm.replace(target_hover, SHOWME_CONTROLLER_HOVER_PATCH, 1)
        anchor_inv = "\t\t\t\treturn old_SetString(text,str)\n\t\t\tend"
        if anchor_inv in norm:
            idx = norm.find(anchor_inv)
            end_hover = norm.find("\n\t\tend)", idx)
            if end_hover != -1:
                insert_at = end_hover + len("\n\t\tend)")
                norm = norm[:insert_at] + SHOWME_CONTROLLER_INV_PATCH + norm[insert_at:]
        return norm
    if key == "02":
        norm = src.replace("\r\n", "\n")
        # MODS_ENABLED=false 时 Switch 的 KnownModIndex.savedata.known_mods 为 nil，跳过 PC 联动 Mod 检测避免 modindex.lua:253 报错
        old_scan = (
            '--If the mod is a]ready loaded at this point\n'
            'for mod_name, key in pairs(CHECK_MODS) do\n'
            '\tHAS_MOD[key] = HAS_MOD[key] or (GLOBAL.KnownModIndex:IsModEnabled(mod_name) and mod_name)\n'
            'end\n'
            '--If the mod hasn\'t loaded yet\n'
            'for k,v in pairs(GLOBAL.KnownModIndex:GetModsToLoad()) do\n'
            '\tlocal mod_type = CHECK_MODS[v]\n'
            '\tif mod_type then\n'
            '\t\tHAS_MOD[mod_type] = v\n'
            '\tend\n\n'
            '    local modinfo = GLOBAL.KnownModIndex:GetModInfo(v)\n'
            '    -- Have to special-case this check because there are so many variants of RPG HUD that this is really the best way to check\n'
            '    if string.match(modinfo.name or "", "RPG HUD") then\n'
            '\t\tHAS_MOD.RPGHUD = true\n'
            '    elseif modinfo.ia_core then --For Shipwrecked and Hamlet port mods (They make use of a single core mod)\n'
            '        HAS_MOD.ISLAND_ADVENTURES = true\n'
            '    end\n'
            'end'
        )
        if old_scan in norm:
            norm = norm.replace(old_scan, '-- Switch: MODS_ENABLED=false，跳过 KnownModIndex 扫描避免 modindex.lua:253 报错', 1)
        # Switch 沙盒禁用裸路径 kleifileexists / softresolvefilepath 以及原版不存在的 widget require，
        # 避免 require 回退 C fopen 触发 2002-6065 (ResultInvalidMountName)
        norm = norm.replace(
            'if DST then\n\tAddClassPostConstruct("widgets/wx78moisturemeter", MoistureMeterPostConstruct)\nend',
            '-- Switch: 原版无 widgets/wx78moisturemeter，避免 require 回退 fopen 触发 2002-6065',
            1,
        ).replace(
            'if DST and SHOWSTATNUMBERS and GLOBAL.kleifileexists("scripts/widgets/inspirationbadge.lua") then',
            'if DST and SHOWSTATNUMBERS then',
            1,
        ).replace(
            'if DST and SHOWSTATNUMBERS and GLOBAL.kleifileexists("scripts/widgets/wandaagebadge.lua") then',
            'if DST and SHOWSTATNUMBERS then',
            1,
        ).replace(
            'if GLOBAL.softresolvefilepath("scripts/widgets/beefalowidget.lua") then',
            'if false then -- Switch: 原版无 widgets/beefalowidget，避免触发 2002-6065',
            1,
        )
        return norm
    if key == "11":
        norm = src.replace("\r\n", "\n")
        # Switch DST 原版 stackable_replica 仅用 6-bit net_smallbyte（上限 64），
        # 堆叠超 64 时服务端已把捡起物品合并销毁，但网络同步卡死在 64 导致物品“消失”。
        # 用 net_ushortint（0..65535）在服务端与客户端对称扩展堆叠数与上限同步。
        stack_replica_patch = (
            '\nAddClassPostConstruct("components/stackable_replica", function(self, inst)\n'
            '    local ent = inst or self.inst\n'
            '    local net_ushortint = rawget(GLOBAL, "net_ushortint")\n'
            '    if ent == nil or net_ushortint == nil then\n'
            '        return\n'
            '    end\n'
            '    self._dst_stacksize = net_ushortint(ent.GUID, "stackable._dst_stacksize", "stacksizedirty")\n'
            '    self._dst_maxsize = net_ushortint(ent.GUID, "stackable._dst_maxsize")\n'
            '\n'
            '    local _orig_SetStackSize = self.SetStackSize\n'
            '    function self:SetStackSize(stacksize)\n'
            '        local sz = tonumber(stacksize) or 1\n'
            '        if sz < 1 then sz = 1 end\n'
            '        if sz > 65535 then sz = 65535 end\n'
            '        sz = math.floor(sz)\n'
            '        self._dst_stacksize:set(sz)\n'
            '        if _orig_SetStackSize ~= nil then\n'
            '            pcall(_orig_SetStackSize, self, sz > 64 and 64 or sz)\n'
            '        end\n'
            '    end\n'
            '\n'
            '    local _orig_StackSize = self.StackSize\n'
            '    function self:StackSize()\n'
            '        if self.GetPreviewStackSize ~= nil then\n'
            '            local pv = self:GetPreviewStackSize()\n'
            '            if pv ~= nil then return pv end\n'
            '        elseif type(self._previewstacksize) == "number" then\n'
            '            return self._previewstacksize\n'
            '        elseif type(self._previewstacksize) == "table" and ent.stackable_preview_context ~= nil then\n'
            '            local pv = self._previewstacksize[ent.stackable_preview_context]\n'
            '            if pv ~= nil then return pv end\n'
            '        end\n'
            '        local v = self._dst_stacksize:value()\n'
            '        if v ~= nil and v > 0 then\n'
            '            return v\n'
            '        end\n'
            '        return _orig_StackSize ~= nil and _orig_StackSize(self) or 1\n'
            '    end\n'
            '\n'
            '    local _orig_SetMaxSize = self.SetMaxSize\n'
            '    function self:SetMaxSize(maxsize)\n'
            '        local mz = tonumber(maxsize) or 1\n'
            '        if mz == math.huge or mz > 65535 then\n'
            '            mz = 65535\n'
            '        elseif mz < 1 then\n'
            '            mz = 1\n'
            '        else\n'
            '            mz = math.floor(mz)\n'
            '        end\n'
            '        self._dst_maxsize:set(mz)\n'
            '        if _orig_SetMaxSize ~= nil then\n'
            '            pcall(_orig_SetMaxSize, self, maxsize)\n'
            '        end\n'
            '    end\n'
            '\n'
            '    local _orig_MaxSize = self.MaxSize\n'
            '    function self:MaxSize()\n'
            '        if self._ignoremaxsize ~= nil and self._ignoremaxsize:value() then\n'
            '            return math.huge\n'
            '        end\n'
            '        local mv = self._dst_maxsize:value()\n'
            '        if mv ~= nil and mv > 0 then\n'
            '            return mv\n'
            '        end\n'
            '        return _orig_MaxSize ~= nil and _orig_MaxSize(self) or 99\n'
            '    end\n'
            '\n'
            '    if self.OriginalMaxSize ~= nil then\n'
            '        local _orig_OriginalMaxSize = self.OriginalMaxSize\n'
            '        function self:OriginalMaxSize()\n'
            '            local mv = self._dst_maxsize:value()\n'
            '            if mv ~= nil and mv > 0 then\n'
            '                return mv\n'
            '            end\n'
            '            return _orig_OriginalMaxSize(self)\n'
            '        end\n'
            '    end\n'
            'end)\n'
        )
        return norm + stack_replica_patch
    if key == "10":
        norm = src.replace("\r\n", "\n")
        # 1. Dedicated Server 不加载客户端 UI widgets/inventorybar，且用 rawget 避免 strict.lua 报错
        old_header = (
            'local require = GLOBAL.require\n'
            'local TheInput = GLOBAL.TheInput\n'
            'local ThePlayer = GLOBAL.ThePlayer\n'
            'local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            'local Inv = require "widgets/inventorybar"'
        )
        new_header = (
            'local require = GLOBAL.require\n'
            'local TheInput = rawget(GLOBAL, "TheInput")\n'
            'local ThePlayer = rawget(GLOBAL, "ThePlayer")\n'
            'local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            'local IsDedicated = GLOBAL.TheNet:IsDedicated()\n'
            'local Inv = (not IsDedicated) and require("widgets/inventorybar") or nil'
        )
        if old_header in norm:
            norm = norm.replace(old_header, new_header, 1)

        # 2. 保留现代版 DST 自带的 EQUIPSLOTS.BEARD，且用确定性顺序追加 EQUIPSLOT_IDS
        old_slots = (
            'GLOBAL.EQUIPSLOTS=\n'
            '{\n'
            '    HANDS = "hands",\n'
            '    HEAD = "head",\n'
            '    BODY = "body",\n'
            '    BACK = "back",\n'
            '    NECK = "neck",\n'
            '}\n'
            'GLOBAL.EQUIPSLOT_IDS = {}\n'
            'local slot = 0\n'
            'for k, v in pairs(GLOBAL.EQUIPSLOTS) do\n'
            '    slot = slot + 1\n'
            '    GLOBAL.EQUIPSLOT_IDS[v] = slot\n'
            'end\n'
            'slot = nil'
        )
        new_slots = (
            'GLOBAL.EQUIPSLOTS = rawget(GLOBAL, "EQUIPSLOTS") or { HANDS = "hands", HEAD = "head", BODY = "body" }\n'
            'GLOBAL.EQUIPSLOTS.BACK = "back"\n'
            'GLOBAL.EQUIPSLOTS.NECK = "neck"\n'
            'GLOBAL.EQUIPSLOT_IDS = rawget(GLOBAL, "EQUIPSLOT_IDS") or {}\n'
            'local _max_slot = 0\n'
            'for _, _id in pairs(GLOBAL.EQUIPSLOT_IDS) do\n'
            '    if type(_id) == "number" and _id > _max_slot then _max_slot = _id end\n'
            'end\n'
            'for _, _sname in ipairs({ "hands", "head", "body", "beard", "back", "neck" }) do\n'
            '    if GLOBAL.EQUIPSLOT_IDS[_sname] == nil then\n'
            '        _max_slot = _max_slot + 1\n'
            '        GLOBAL.EQUIPSLOT_IDS[_sname] = _max_slot\n'
            '    end\n'
            'end'
        )
        if old_slots in norm:
            norm = norm.replace(old_slots, new_slots, 1)

        # 3. 转发 Equip 变参并补全 resurrectable 的 return
        norm = norm.replace(
            '        original_FindClosestResurrector(self)',
            '        return original_FindClosestResurrector(self)',
            1,
        ).replace(
            '        original_CanResurrect(self)',
            '        return original_CanResurrect(self)',
            1,
        ).replace(
            '        original_DoResurrect(self)',
            '        return original_DoResurrect(self)',
            1,
        ).replace(
            '    self.Equip = function(self, item, old_to_active)\n'
            '        if original_Equip(self, item, old_to_active) and item and item.components and item.components.equippable then',
            '    self.Equip = function(self, item, old_to_active, ...)\n'
            '        if original_Equip(self, item, old_to_active, ...) and item and item.components and item.components.equippable then',
            1,
        )

        # 4. 仅在非 Dedicated 客户端注册 widgets/inventorybar UI 钩子，并保护 bgcover 判空
        norm = norm.replace(
            '        self.bgcover:SetScale(1.35,1,1.25)',
            '        if self.bgcover ~= nil then self.bgcover:SetScale(1.35,1,1.25) end',
            1,
        ).replace(
            '            self:AddEquipSlot(GLOBAL.EQUIPSLOTS.NECK, "images/neck.xml", "neck.tex")',
            '            self:AddEquipSlot(GLOBAL.EQUIPSLOTS.NECK, "images/neck.xml", "neck.tex")\n'
            '            self.rebuild_pending = true',
            1,
        ).replace(
            'AddGlobalClassPostConstruct("widgets/inventorybar", "Inv", function()',
            'if not IsDedicated and Inv ~= nil then\nAddGlobalClassPostConstruct("widgets/inventorybar", "Inv", function()',
            1,
        ).replace(
            '    function Inv:Rebuild()\n'
            '        Inv_Rebuild_base(self)\n'
            '        Inv:LoadExtraSlots(self)\n'
            '    end\n'
            'end)',
            '    function Inv:Rebuild()\n'
            '        Inv_Rebuild_base(self)\n'
            '        Inv:LoadExtraSlots(self)\n'
            '    end\n'
            'end)\n'
            'end',
            1,
        )
        return norm
    if key == "15":
        norm = src.replace("\r\n", "\n")
        # 1. MOREEQUIPSLOTS 段：服务端不加载 widgets/inventorybar，确定性 EQUIPSLOT_IDS，补全 return，修复客户端 replica.container
        old_m_hdr = (
            '    local require = GLOBAL.require\n'
            '    local TheInput = GLOBAL.TheInput\n'
            '    local ThePlayer = GLOBAL.ThePlayer\n'
            '    local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            '    local Inv = require "widgets/inventorybar"'
        )
        new_m_hdr = (
            '    local require = GLOBAL.require\n'
            '    local TheInput = rawget(GLOBAL, "TheInput")\n'
            '    local ThePlayer = rawget(GLOBAL, "ThePlayer")\n'
            '    local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            '    local IsDedicated = GLOBAL.TheNet:IsDedicated()\n'
            '    local Inv = (not IsDedicated) and require("widgets/inventorybar") or nil'
        )
        if old_m_hdr in norm:
            norm = norm.replace(old_m_hdr, new_m_hdr, 1)

        old_m_slots = (
            '    GLOBAL.EQUIPSLOTS =\n'
            '    {\n'
            '        HANDS = "hands",\n'
            '        HEAD = "head",\n'
            '        BODY = "body",\n'
            '        BEARD = "beard",\n'
            '        BACK = "back",\n'
            '        NECK = "neck",\n'
            '    }\n'
            '    GLOBAL.EQUIPSLOT_IDS = {}\n'
            '    local slot = 0\n'
            '    for k, v in pairs(GLOBAL.EQUIPSLOTS) do\n'
            '        slot = slot + 1\n'
            '        GLOBAL.EQUIPSLOT_IDS[v] = slot\n'
            '    end\n'
            '    slot = nil'
        )
        new_m_slots = (
            '    GLOBAL.EQUIPSLOTS = rawget(GLOBAL, "EQUIPSLOTS") or { HANDS = "hands", HEAD = "head", BODY = "body", BEARD = "beard" }\n'
            '    GLOBAL.EQUIPSLOTS.BACK = "back"\n'
            '    GLOBAL.EQUIPSLOTS.NECK = "neck"\n'
            '    GLOBAL.EQUIPSLOT_IDS = rawget(GLOBAL, "EQUIPSLOT_IDS") or {}\n'
            '    local _max_slot = 0\n'
            '    for _, _id in pairs(GLOBAL.EQUIPSLOT_IDS) do\n'
            '        if type(_id) == "number" and _id > _max_slot then _max_slot = _id end\n'
            '    end\n'
            '    for _, _sname in ipairs({ "hands", "head", "body", "beard", "back", "neck" }) do\n'
            '        if GLOBAL.EQUIPSLOT_IDS[_sname] == nil then\n'
            '            _max_slot = _max_slot + 1\n'
            '            GLOBAL.EQUIPSLOT_IDS[_sname] = _max_slot\n'
            '        end\n'
            '    end'
        )
        if old_m_slots in norm:
            norm = norm.replace(old_m_slots, new_m_slots, 1)

        norm = norm.replace(
            '            original_FindClosestResurrector(self)',
            '            return original_FindClosestResurrector(self)',
            1,
        ).replace(
            '            original_CanResurrect(self)',
            '            return original_CanResurrect(self)',
            1,
        ).replace(
            '            original_DoResurrect(self)',
            '            return original_DoResurrect(self)',
            1,
        ).replace(
            '    AddGlobalClassPostConstruct("widgets/inventorybar", "Inv", function()',
            '    if not IsDedicated and Inv ~= nil then\n    AddGlobalClassPostConstruct("widgets/inventorybar", "Inv", function()',
            1,
        ).replace(
            '        function Inv:Rebuild()\n'
            '            Inv_Rebuild_base(self)\n'
            '            Inv:LoadExtraSlots(self)\n'
            '        end\n'
            '    end)',
            '        function Inv:Rebuild()\n'
            '            Inv_Rebuild_base(self)\n'
            '            Inv:LoadExtraSlots(self)\n'
            '        end\n'
            '    end)\n'
            '    end',
            1,
        ).replace(
            '                if self.equipslots[eslot] ~= item then\n'
            '                    if eslot == GLOBAL.EQUIPSLOTS.BACK and item.components.container ~= nil then',
            '                if self.equipslots[eslot] == item then\n'
            '                    if eslot == GLOBAL.EQUIPSLOTS.BACK and item.components.container ~= nil then',
            1,
        ).replace(
            '            local item = self:GetEquippedItem(GLOBAL.EQUIPSLOTS.BACK)\n'
            '            return (item ~= nil and item.components.container ~= nil and item.components.container.canbeopened)\n'
            '                and item.components.container\n'
            '                or nil',
            '            local item = self:GetEquippedItem(GLOBAL.EQUIPSLOTS.BACK) or self:GetEquippedItem(GLOBAL.EQUIPSLOTS.BODY)\n'
            '            return (item ~= nil and item.components ~= nil and item.components.container ~= nil and item.components.container.canbeopened)\n'
            '                and item.components.container\n'
            '                or nil',
            1,
        ).replace(
            '            local item = inst.GetEquippedItem(inst, GLOBAL.EQUIPSLOTS.BACK)\n'
            '            return (item ~= nil and item.components.container ~= nil and item.components.container.canbeopened)\n'
            '                and item.components.container\n'
            '                or nil',
            '            local item = inst.GetEquippedItem(inst, GLOBAL.EQUIPSLOTS.BACK) or inst.GetEquippedItem(inst, GLOBAL.EQUIPSLOTS.BODY)\n'
            '            return (item ~= nil and item.replica ~= nil and item.replica.container ~= nil)\n'
            '                and item.replica.container\n'
            '                or nil',
            1,
        ).replace(
            '    function backpackpostinit(inst)\n'
            '        if IsServer then\n'
            '            inst.components.equippable.equipslot = GLOBAL.EQUIPSLOTS.BACK or GLOBAL.EQUIPSLOTS.BODY\n'
            '        end\n'
            '    end',
            '    function backpackpostinit(inst)\n'
            '        if IsServer and inst.components ~= nil and inst.components.equippable ~= nil then\n'
            '            inst.components.equippable.equipslot = GLOBAL.EQUIPSLOTS.BACK or GLOBAL.EQUIPSLOTS.BODY\n'
            '        end\n'
            '    end',
            1,
        ).replace(
            '    function amuletpostinit(inst)\n'
            '        if IsServer then\n'
            '            inst.components.equippable.equipslot = GLOBAL.EQUIPSLOTS.NECK or GLOBAL.EQUIPSLOTS.BODY\n'
            '        end\n'
            '    end',
            '    function amuletpostinit(inst)\n'
            '        if IsServer and inst.components ~= nil and inst.components.equippable ~= nil then\n'
            '            inst.components.equippable.equipslot = GLOBAL.EQUIPSLOTS.NECK or GLOBAL.EQUIPSLOTS.BODY\n'
            '        end\n'
            '    end',
            1,
        )

        # 2. INVENTORYSIZE 段：纯服务端跳过所有客户端 widgets/* require 与 inventorybar UI 重写
        old_inv_hdr = (
            'local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            'local TheInput = GLOBAL.TheInput\n'
            'local ThePlayer = GLOBAL.ThePlayer\n'
            'local net_entity = GLOBAL.net_entity\n\n'
            'MAXITEMSLOTS = INVENTORYSIZE\n\n'
            '_G = GLOBAL\n'
            'local TheNet = _G.rawget(_G, "TheNet")\n\n'
            'local inventory = require("components/inventory")\n'
            'local inventory_replica = require("components/inventory_replica")\n'
            'local inventorybar = require("widgets/inventorybar")\n'
            'local InvSlot = require("widgets/invslot")\n'
            'local Image = require("widgets/image")\n'
            'local Widget = require("widgets/widget")\n'
            'local EquipSlot = require("widgets/equipslot")\n'
            'local ItemTile = require("widgets/itemtile")\n'
            'local Text = require("widgets/text")\n'
            'local HudCompass = require "widgets/hudcompass"\n'
            'local ThreeSlice = require("widgets/threeslice")\n'
            'local TEMPLATES = require "widgets/templates"\n'
            'local SourceModifierList = require("util/sourcemodifierlist")\n'
            'local Profile = GLOBAL.Profile'
        )
        new_inv_hdr = (
            'local IsServer = GLOBAL.TheNet:GetIsServer()\n'
            'local IsDedicated = GLOBAL.TheNet:IsDedicated()\n'
            'local TheInput = rawget(GLOBAL, "TheInput")\n'
            'local ThePlayer = rawget(GLOBAL, "ThePlayer")\n'
            'local net_entity = rawget(GLOBAL, "net_entity")\n\n'
            'MAXITEMSLOTS = INVENTORYSIZE\n\n'
            '_G = GLOBAL\n'
            'local TheNet = _G.rawget(_G, "TheNet")\n\n'
            'local inventory = require("components/inventory")\n'
            'local inventory_replica = require("components/inventory_replica")\n'
            'local inventorybar = (not IsDedicated) and require("widgets/inventorybar") or nil\n'
            'local InvSlot = (not IsDedicated) and require("widgets/invslot") or nil\n'
            'local Image = (not IsDedicated) and require("widgets/image") or nil\n'
            'local Widget = (not IsDedicated) and require("widgets/widget") or nil\n'
            'local EquipSlot = (not IsDedicated) and require("widgets/equipslot") or nil\n'
            'local ItemTile = (not IsDedicated) and require("widgets/itemtile") or nil\n'
            'local Text = (not IsDedicated) and require("widgets/text") or nil\n'
            'local HudCompass = (not IsDedicated) and require("widgets/hudcompass") or nil\n'
            'local ThreeSlice = (not IsDedicated) and require("widgets/threeslice") or nil\n'
            'local TEMPLATES = (not IsDedicated) and require("widgets/templates") or nil\n'
            'local SourceModifierList = require("util/sourcemodifierlist")\n'
            'local Profile = rawget(GLOBAL, "Profile")'
        )
        if old_inv_hdr in norm:
            norm = norm.replace(old_inv_hdr, new_inv_hdr, 1)

        # 3. 保护客户端 UI 区块，修补未声明全局变量 owner_prefab、bgcover 与 openhint 判空，
        #    隐藏半宽原版木框、将 45 格整体缩放到 0.66 适配 Switch 1280px 屏幕，并直接注册 5 格装备栏
        norm = norm.replace(
            '            self.bgcover:SetScale(1.35,1,1.25)',
            '            if self.bgcover ~= nil then self.bgcover:SetScale(1.35,1,1.25) end',
            1,
        ).replace(
            '                self:AddEquipSlot(GLOBAL.EQUIPSLOTS.BACK, "images/back.xml", "back.tex")\n'
            '                self:AddEquipSlot(GLOBAL.EQUIPSLOTS.NECK, "images/neck.xml", "neck.tex")',
            '                self:AddEquipSlot(GLOBAL.EQUIPSLOTS.BACK, "images/hud.xml", "equip_slot_body.tex")\n'
            '                self:AddEquipSlot(GLOBAL.EQUIPSLOTS.NECK, "images/hud.xml", "equip_slot_body.tex")\n'
            '                self.rebuild_pending = true',
            1,
        ).replace(
            '        self.bg = self.root:AddChild(ThreeSlice(HUD_ATLAS, "inventory_corner.tex", "inventory_filler.tex"))',
            '        self.bg = self.root:AddChild(ThreeSlice(HUD_ATLAS, "inventory_corner.tex", "inventory_filler.tex"))\n'
            '        self.bg:Hide()\n'
            '        if MAXITEMSLOTS == 45 then self.root:SetScale(0.90, 0.90, 1) end',
            1,
        ).replace(
            '    local function InventorybarRework(self)\n'
            '        function self:Rebuild()',
            '    local function InventorybarRework(self)\n'
            '        if MOREEQUIPSLOTS and self.addextraslots == nil then\n'
            '            self.addextraslots = 1\n'
            '            self:AddEquipSlot(GLOBAL.EQUIPSLOTS.BACK, "images/hud.xml", "equip_slot_body.tex")\n'
            '            self:AddEquipSlot(GLOBAL.EQUIPSLOTS.NECK, "images/hud.xml", "equip_slot_body.tex")\n'
            '        end\n'
            '        function self:Rebuild()',
            1,
        ).replace(
            '            if softresolvefilepath(atlas_name) == nil then',
            '            if true then',
            1,
        ).replace(
            '                self.bgcover:SetScale(1.22, 1, 1)',
            '                if self.bgcover ~= nil then self.bgcover:SetScale(1.22, 1, 1) end',
            1,
        ).replace(
            '                self.bgcover:SetScale(1.15, 1, 1)',
            '                if self.bgcover ~= nil then self.bgcover:SetScale(1.15, 1, 1) end',
            1,
        ).replace(
            '    local inventorybar_CTorBase = inventorybar._ctor or function() return true end',
            '    if not IsDedicated and inventorybar ~= nil then\n    local inventorybar_CTorBase = inventorybar._ctor or function() return true end',
            1,
        ).replace(
            '                atlas_name = HUD_CHARACTERS[owner_prefab] or HUD_ATLAS',
            '                atlas_name = HUD_CHARACTERS[self.owner.prefab] or HUD_ATLAS',
            1,
        ).replace(
            '            self.openhint:Hide()',
            '            if self.openhint ~= nil then self.openhint:Hide() end',
            1,
        ).replace(
            '    AddClassPostConstruct("widgets/inventorybar", newOnUpdatefor45slots)\n\nend',
            '    AddClassPostConstruct("widgets/inventorybar", newOnUpdatefor45slots)\n    end\n\nend',
            1,
        )
        return norm
    if key == "16":
        norm = src.replace("\r\n", "\n")
        # 兼容 Switch DST 版本差异：action 或 TUNING 键值不存在时优雅跳过，不抛 nil 异常
        old_fn = (
            'local function ChangeAction(action, fn, name)\n'
            '    if name then\n'
            '        AddStategraphActionHandler(name, GLOBAL.ActionHandler(action, fn))\n'
            '    else\n'
            '        AddStategraphActionHandler("wilson", GLOBAL.ActionHandler(action, fn))\n'
            '        AddStategraphActionHandler("wilson_client", GLOBAL.ActionHandler(action, fn))\n'
            '    end\n'
            'end\n\n'
            'local function GetIntegerSettingTimes(setting, originTimes)\n'
            '    local settingValue = GetModConfigData(setting)\n'
            '    if settingValue == 0 then\n'
            '        return 1\n'
            '    else\n'
            '        return math.ceil(settingValue * originTimes)\n'
            '    end\n'
            'end'
        )
        new_fn = (
            'local function ChangeAction(action, fn, name)\n'
            '    -- 注意：DST 里 ActionHandler 是 Class 表（type == "table"），不是 "function"\n'
            '    if action == nil or rawget(GLOBAL, "ActionHandler") == nil then\n'
            '        return\n'
            '    end\n'
            '    if name then\n'
            '        AddStategraphActionHandler(name, GLOBAL.ActionHandler(action, fn))\n'
            '    else\n'
            '        AddStategraphActionHandler("wilson", GLOBAL.ActionHandler(action, fn))\n'
            '        AddStategraphActionHandler("wilson_client", GLOBAL.ActionHandler(action, fn))\n'
            '    end\n'
            'end\n\n'
            'local function GetIntegerSettingTimes(setting, originTimes)\n'
            '    if type(originTimes) ~= "number" then\n'
            '        return originTimes\n'
            '    end\n'
            '    local settingValue = GetModConfigData(setting)\n'
            '    if settingValue == 0 then\n'
            '        return 1\n'
            '    else\n'
            '        return math.ceil(settingValue * originTimes)\n'
            '    end\n'
            'end'
        )
        if old_fn in norm:
            norm = norm.replace(old_fn, new_fn, 1)
        # 兼容旧存档已生成的树和石头：在 workable:WorkedBy 中按倍率放大单次砍树/挖矿效率
        norm = norm + (
            '\n-- Switch 旧存档兼容：放大 CHOP/MINE 每次挥动的工作量，已保存的树和石头也能立刻生效\n'
            'AddComponentPostInit("workable", function(self)\n'
            '    local _orig_workedby = self.WorkedBy\n'
            '    if type(_orig_workedby) ~= "function" then return end\n'
            '    self.WorkedBy = function(self, worker, numworks, ...)\n'
            '        local act = self.action\n'
            '        local n = numworks or 1\n'
            '        if act == GLOBAL.ACTIONS.CHOP then\n'
            '            local m = GetModConfigData("ChopTimes")\n'
            '            if m == 0 then n = math.max(n, self.workleft or 99)\n'
            '            elseif type(m) == "number" and m > 0 and m < 1 then n = n / m end\n'
            '        elseif act == GLOBAL.ACTIONS.MINE then\n'
            '            local m = GetModConfigData("MineTimes")\n'
            '            if m == 0 then n = math.max(n, self.workleft or 99)\n'
            '            elseif type(m) == "number" and m > 0 and m < 1 then n = n / m end\n'
            '        end\n'
            '        return _orig_workedby(self, worker, n, ...)\n'
            '    end\n'
            'end)\n'
        )
        return norm
    return src


def build_workshop_overrides(workshop_dir, selected_keys, romfs_root=None):
    """把指定的 workshop-mods 打包进单个纯 Lua globalvariableoverrides.lua，并复制声明的资产到 romfs/。"""
    virtual_modules = {}
    mod_entries = []
    short_names = []
    copied_assets = []

    for key in selected_keys:
        if key not in WORKSHOP_PRESETS:
            raise ValueError(f"未知的 workshop mod 编号：{key}（可选：{', '.join(WORKSHOP_PRESETS)}）")
        preset = WORKSHOP_PRESETS[key]
        inline_src = preset.get("inline_modmain")
        mod_dir = workshop_dir / preset["dir"]
        if inline_src is None and not (mod_dir / "modmain.lua").is_file():
            raise FileNotFoundError(f"找不到 {mod_dir / 'modmain.lua'}")

        # 收集 scripts/ 下的模块，通过虚拟 require 暴露
        scripts_dir = mod_dir / "scripts"
        if inline_src is None and scripts_dir.is_dir():
            for lua_f in sorted(scripts_dir.rglob("*.lua")):
                mod_key = lua_f.relative_to(scripts_dir).with_suffix("").as_posix()
                raw_mod = lua_f.read_text(encoding="utf-8", errors="replace")
                virtual_modules[mod_key] = patch_virtual_module(mod_key, raw_mod)

        # 复制运行时贴图/动画资产到 romfs/images/ 与 romfs/anim/（由 LayeredFS 挂载为原生资产）
        if inline_src is None and romfs_root is not None:
            for adir_name in preset.get("asset_dirs", []):
                adir = mod_dir / adir_name
                if not adir.is_dir():
                    continue
                for af in sorted(adir.rglob("*")):
                    if not af.is_file() or af.name.startswith("."):
                        continue
                    rel = af.relative_to(mod_dir)
                    dst = romfs_root / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(af, dst)
                    copied_assets.append(rel.as_posix())

        # 收集 modimport 辅助脚本
        files_lua_parts = []
        for rel in preset["include_files"]:
            src = (mod_dir / rel).read_text(encoding="utf-8", errors="replace")
            files_lua_parts.append(f"[{lua_literal(rel)}] = {lua_long_string(src)}")
        files_table = "{\n" + ",\n".join(files_lua_parts) + "\n}" if files_lua_parts else "{}"

        raw_modmain = inline_src if inline_src is not None else (mod_dir / "modmain.lua").read_text(encoding="utf-8", errors="replace")
        modmain_src = patch_workshop_modmain(key, raw_modmain)
        mod_entries.append(
            "{\n"
            f"    name = {lua_literal(preset['dir'])},\n"
            f"    short = {lua_literal(preset['short'])},\n"
            f"    version = {lua_literal(preset['version'])},\n"
            f"    client_only = {lua_literal(preset['client_only'])},\n"
            f"    config = {lua_literal(preset['config'])},\n"
            f"    modinfo = {{ name = {lua_literal(preset['short'])}, version = {lua_literal(preset['version'])} }},\n"
            f"    files = {files_table},\n"
            f"    modmain = {lua_long_string(modmain_src)},\n"
            "}"
        )
        short_names.append(preset["short"])

    vmod_parts = [f"[{lua_literal(k)}] = {lua_long_string(v)}" for k, v in sorted(virtual_modules.items())]
    vmod_table = "{\n" + ",\n".join(vmod_parts) + "\n}" if vmod_parts else "{}"
    mods_table = "{\n" + ",\n".join(mod_entries) + "\n}"
    badge = f"R17.1 {len(short_names)}mods"

    return (
        WORKSHOP_LOADER
        .replace("@@VIRTUAL_MODULES@@", vmod_table)
        .replace("@@WORKSHOP_MODS@@", mods_table)
        .replace("@@BADGE_LABEL@@", lua_literal(badge))
    ), copied_assets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--romfs", default="/tmp/dst_romfs")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "overlay"))
    ap.add_argument("--mods", default="dst-test-mod")
    ap.add_argument("--workshop", default="11,13,08,01",
                    help="workshop 模式下要打包的编号列表，逗号分隔，默认 11,13,08,01")
    ap.add_argument("--workshop-dir", default=str(Path(__file__).resolve().parent / "workshop-mods"))
    ap.add_argument("--mode", choices=("normal", "no-mod-load", "sync-no-mod-load", "vanilla", "scoped-load", "trace-load", "lua-loader", "workshop"), default="scoped-load",
                    help="默认 scoped-load；lua-loader=R13最小验证，workshop=R14多工坊Mod打包")
    args = ap.parse_args()

    romfs = Path(args.romfs)
    if args.mode not in ("lua-loader", "workshop") and not (romfs / "scripts" / "modindex.lua").is_file():
        sys.exit("找不到 %s/scripts/modindex.lua，先用 hactool 解包" % romfs)

    out = Path(args.out)
    root = out / "atmosphere" / "contents" / TITLE_ID / "romfs"
    scripts = root / "scripts"
    mods_dir = root / "mods"

    if out.exists():
        shutil.rmtree(out)
    scripts.mkdir(parents=True)

    if args.mode == "workshop":
        keys = [k.strip() for k in args.workshop.split(",") if k.strip()]
        overrides, copied_assets = build_workshop_overrides(Path(args.workshop_dir), keys, romfs_root=root)
        (scripts / "globalvariableoverrides.lua").write_text(overrides, encoding="utf-8")
        n = len(list(root.rglob("*")))
        print("已生成：%s（%d 个条目，模式 workshop；打包 %s；资产 %d 个；不含 mods/ 目录、不打开 MODS_ENABLED）"
              % (root, n, ",".join(keys), len(copied_assets)))
        for p in sorted(root.rglob("*")):
            if p.is_file():
                print("  %8d  %s" % (p.stat().st_size, p.relative_to(root)))
        return

    overrides = OVERRIDES
    if args.mode in ("no-mod-load", "sync-no-mod-load"):
        overrides += NO_MOD_LOAD
    if args.mode == "sync-no-mod-load":
        overrides += SYNC_STARTUP
    if args.mode in ("scoped-load", "trace-load"):
        overrides = SCOPED_OVERRIDES
    if args.mode == "trace-load":
        overrides += "\n" + (Path(__file__).resolve().parent / "patches/server_probe.lua").read_text(encoding="utf-8")
    if args.mode == "vanilla":
        shutil.copyfile(romfs / "scripts" / "globalvariableoverrides.lua",
                        scripts / "globalvariableoverrides.lua")
    else:
        (scripts / "globalvariableoverrides.lua").write_text(overrides, encoding="utf-8")

    names = [m.strip() for m in args.mods.split(",") if m.strip()]

    if args.mode == "lua-loader":
        overrides = LUA_LOADER.replace("@@MODSOURCE@@", lua_long_string(R12_MODMAIN))
        (scripts / "globalvariableoverrides.lua").write_text(overrides, encoding="utf-8")
        n = len(list(root.rglob("*")))
        print("已生成：%s（%d 个条目，模式 %s；不含 mods/ 目录、不打开 MODS_ENABLED）"
              % (root, n, args.mode))
        for p in sorted(root.rglob("*")):
            if p.is_file():
                print("  %8d  %s" % (p.stat().st_size, p.relative_to(root)))
        return

    mods_dir.mkdir(parents=True, exist_ok=True)
    (mods_dir / "modsettings.lua").write_text(MODSETTINGS % names[0], encoding="utf-8")

    for name in names:
        d = mods_dir / name
        d.mkdir(parents=True)
        (d / "modinfo.lua").write_text(MODINFO, encoding="utf-8")
        modmain = MODMAIN.replace("DST-MOD R9", "DST-MOD R10") if args.mode == "trace-load" else MODMAIN
        (d / "modmain.lua").write_text(modmain, encoding="utf-8")

    n = len(list(root.rglob("*")))
    print("已生成：%s（%d 个条目，模式 %s）" % (root, n, args.mode))
    for p in sorted(root.rglob("*")):
        if p.is_file():
            print("  %8d  %s" % (p.stat().st_size, p.relative_to(root)))


if __name__ == "__main__":
    main()

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lupa.lua51 import LuaRuntime
from lupa.lua54 import LuaRuntime as LuaWithoutLegacyArg
import build_overlay


class DiagnosticOverlayTests(unittest.TestCase):
    def generate(self, mode):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "romfs/scripts").mkdir(parents=True)
            (root / "romfs/scripts/modindex.lua").write_text("-- fixture")
            result = subprocess.run([
                sys.executable, str(Path(__file__).with_name("build_overlay.py")),
                "--romfs", str(root / "romfs"), "--out", str(root / "out"),
                "--mode", mode,
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            overlay = root / "out/atmosphere/contents/010090100E334000/romfs/scripts/globalvariableoverrides.lua"
            return overlay.read_text()

    def runtime(self):
        lua = LuaRuntime()
        lua.execute('''
                calls = 0
                async_reads = 0
                settings_loaded = false
                IsInFrontEnd = function() return true end
                TheSim = {}
                package.assetpath = {{path = ""}}
                ModManager = {LoadMods = function() calls = calls + 1 end}
                local runmodfn = function(fn) return fn end
                ModManager.GetPostInitFns = function()
                    return {runmodfn(function() end)}
                end
                KnownModIndex = {
                    forceddirs = {},
                    UpdateModInfo = function() end,
                    UpdateModSettings = function() settings_loaded = true end,
                    Load = function(self, callback) async_reads = async_reads + 1 end,
                    BeginStartupSequence = function(self, callback) async_reads = async_reads + 1 end,
                }
                require = function() return true end
            ''')
        return lua

    def test_no_mod_load_keeps_switch_enabled_but_never_calls_loader(self):
        lua = self.runtime()
        lua.execute(self.generate("no-mod-load"))
        lua.execute('ModManager:LoadMods(); require("mods"); ModManager:LoadMods()')
        self.assertEqual(lua.globals().calls, 0)
        self.assertTrue(lua.globals().MODS_ENABLED)

    def test_sync_probe_initializes_before_native_render_can_resume(self):
        lua = self.runtime()
        lua.execute(self.generate("sync-no-mod-load"))
        lua.execute('''
            initialized = false
            KnownModIndex:Load(function()
                KnownModIndex:BeginStartupSequence(function()
                    ModManager:LoadMods()
                    initialized = true
                end)
            end)
        ''')
        self.assertTrue(lua.globals().initialized)
        self.assertTrue(lua.globals().settings_loaded)
        self.assertTrue(lua.globals().KnownModIndex.startingup)
        self.assertEqual(lua.globals().async_reads, 0)
        self.assertEqual(lua.globals().calls, 0)

    def test_scoped_loader_is_installed_immediately_and_restores_console_flag(self):
        lua = self.runtime()
        lua.execute('''
            ModManager.LoadMods = function()
                assert(MODS_ENABLED)
                calls = calls + 1
                KnownModIndex:UpdateModInfo()
                table.insert(package.assetpath, {path="mods/dst-test-mod/"})
            end
        ''')
        lua.execute(self.generate("scoped-load"))
        self.assertFalse(lua.globals().MODS_ENABLED)
        lua.execute('ModManager:LoadMods()')
        self.assertEqual(lua.globals().calls, 1)
        self.assertTrue(lua.globals().settings_loaded)
        self.assertTrue(lua.globals().KnownModIndex.forceddirs['dst-test-mod'])
        self.assertFalse(lua.globals().MODS_ENABLED)
        self.assertEqual(lua.eval('#package.assetpath'), 1)

    def test_scoped_loader_restores_console_flag_even_on_lua_error(self):
        lua = self.runtime()
        lua.execute('ModManager.LoadMods = function() error("loader failed") end')
        lua.execute(self.generate("scoped-load"))
        lua.execute('ok, err = pcall(function() ModManager:LoadMods() end)')
        self.assertFalse(lua.globals().ok)
        self.assertIn('loader failed', lua.globals().err)
        self.assertFalse(lua.globals().MODS_ENABLED)

    def test_mod_uses_global_spawn_and_only_grants_on_master_sim(self):
        for ismaster, expected in ((True, 1), (False, 0)):
            with self.subTest(ismaster=ismaster):
                lua = LuaRuntime()
                lua.execute('''
                    count = 0
                    GLOBAL = {
                        TheWorld = {ismastersim = true},
                        SpawnPrefab = function(name)
                            assert(name == "goldnugget")
                            return {prefab = name}
                        end,
                        STRINGS = {UI = {MAINSCREEN = {CREATE = "Create"}}},
                    }
                    AddPlayerPostInit = function(fn) postinit = fn end
                    inst = {
                        IsValid = function() return true end,
                        DoTaskInTime = function(self, delay, fn) fn() end,
                        components = {inventory = {
                            GiveItem = function(self, item)
                                assert(item.prefab == "goldnugget")
                                count = count + 1
                            end,
                        }},
                    }
                ''')
                lua.globals().GLOBAL.TheWorld.ismastersim = ismaster
                lua.execute(build_overlay.MODMAIN)
                lua.execute('postinit(inst)')
                self.assertEqual(lua.globals().count, expected)

    def test_callback_bridge_does_not_require_legacy_arg_and_keeps_nil_arguments(self):
        # Switch's Lua lacks the legacy implicit `arg` table. Lua 5.4 models
        # that difference here; the emitted patch itself remains Lua 5.1 syntax.
        lua = LuaWithoutLegacyArg()
        lua.execute('''
            unpack = table.unpack
            TheSim = {}
            package.assetpath = {{path = ""}}
            KnownModIndex = {UpdateModInfo = function() end}
            ModManager = {LoadMods = function() end}
            require = function() return true end
            local runmodfn = function(fn, mod, modtype)
                return function(...)
                    return fn(unpack(arg))
                end
            end
            ModManager.GetPostInitFns = function(self, fn)
                return {runmodfn(fn, {modname="dst-test-mod"}, "PrefabPostInitAny")}
            end
        ''')
        lua.execute(self.generate("scoped-load"))
        lua.execute('''
            observed = nil
            local callbacks = ModManager:GetPostInitFns(function(...)
                observed = {n=select("#", ...), ...}
                return "called"
            end)
            result = callbacks[1]("player", nil, "tail", nil)
        ''')
        self.assertEqual(lua.globals().result, "called")
        self.assertEqual(lua.globals().observed.n, 4)
        self.assertEqual(lua.globals().observed[1], "player")
        self.assertIsNone(lua.globals().observed[2])
        self.assertEqual(lua.globals().observed[3], "tail")

    def test_trace_overlay_displays_native_status_and_remote_server_error(self):
        lua = self.runtime()
        lua.execute('''
            now = 120
            GetTime = function() return now end
            TheSim.GetGameIndex = function() return 0 end
            TheSim.SendCommandToInstance = function() end
            TheNet = {
                GetChildProcessStatus = function() return 1 end,
                GetChildProcessError = function() return false end,
            }
            Popup = {OnUpdate = function(self, dt) self.updated = true end}
            package.loaded["screens/launchingserverpopup"] = Popup
            require = function(name) return package.loaded[name] or true end
            local function widget()
                return {
                    SetString = function(self, value) self.value = value end,
                    SetSize = function() end,
                    SetRegionSize = function() end,
                }
            end
            popup = {launchtime=0, title=widget(), text=widget()}
        ''')
        lua.execute(self.generate("trace-load"))
        lua.execute('DSTModProbeReceive("2|load_mods:error|missing server API"); Popup.OnUpdate(popup, 0.1)')
        self.assertTrue(lua.globals().popup.updated)
        self.assertIn("state=1", lua.globals().popup.title.value)
        self.assertIn("120s", lua.globals().popup.title.value)
        self.assertIn("load_mods:error", lua.globals().popup.text.value)
        self.assertIn("missing server API", lua.globals().popup.text.value)

    def test_r13_worldgen_vm_exits_cleanly_under_strict_globals(self):
        lua = LuaRuntime()
        lua.execute('''
            -- Simulate DST strict.lua: any undeclared global read or write throws!
            setmetatable(_G, {
                __index = function(_, k) error("variable '" .. tostring(k) .. "' is not declared", 2) end,
                __newindex = function(_, k, v) error("assign to undeclared variable '" .. tostring(k) .. "'", 2) end,
            })
        ''')
        # WorldGen VM has NO TheNet, NO ModManager, NO STRINGS, NO IsInFrontEnd
        lua.execute(self.generate("lua-loader"))
        self.assertFalse(lua.eval('rawget(_G, "MODS_ENABLED")'))

    def test_r13_server_vm_under_strict_and_no_arg_keeps_modmanager_clean_and_grants_gold(self):
        # Lua 5.4 has no implicit `arg` table + strict.lua metatable!
        lua = LuaWithoutLegacyArg()
        lua.execute('''
            rawset(_G, "unpack", table.unpack)
            rawset(_G, "MODS_ENABLED", false)
            rawset(_G, "TheNet", { IsDedicated = function() return true end })
            rawset(_G, "TheWorld", { ismastersim = true })
            rawset(_G, "gold_count", 0)
            rawset(_G, "said", nil)
            rawset(_G, "SpawnPrefab", function(name)
                assert(name == "goldnugget")
                return { prefab = name }
            end)
            rawset(_G, "ModManager", {
                mods = {},
                enabledmods = {},
                LoadMods = function(self)
                    assert(not rawget(_G, "MODS_ENABLED"), "MODS_ENABLED must stay false")
                end,
                GetPostInitFns = function(self, ftype, id)
                    -- Original returns empty because enabledmods is intentionally untouched!
                    assert(#self.mods == 0 and #self.enabledmods == 0)
                    return {}
                end,
            })
            rawset(_G, "require", function(name) return true end)
            setmetatable(_G, {
                __index = function(_, k) error("variable '" .. tostring(k) .. "' is not declared", 2) end,
                __newindex = function(_, k, v) error("assign to undeclared variable '" .. tostring(k) .. "'", 2) end,
            })
        ''')
        lua.execute(self.generate("lua-loader"))
        self.assertFalse(lua.eval('rawget(_G, "MODS_ENABLED")'))
        lua.execute('''
            ModManager:LoadMods()
            local inst = {
                prefab = "wilson",
                IsValid = function() return true end,
                HasTag = function(self, tag) return tag == "player" end,
                DoTaskInTime = function(self, delay, fn) fn() end,
                components = {
                    inventory = {
                        GiveItem = function(self, item)
                            assert(item.prefab == "goldnugget")
                            rawset(_G, "gold_count", rawget(_G, "gold_count") + 1)
                        end
                    },
                    talker = {
                        Say = function(self, msg) rawset(_G, "said", msg) end
                    }
                }
            }
            for _, cb in ipairs(ModManager:GetPostInitFns("PlayerPostInit")) do
                cb(inst)
            end
            for _, cb in ipairs(ModManager:GetPostInitFns("PrefabPostInitAny")) do
                cb(inst)
            end
        ''')
        self.assertFalse(lua.eval('rawget(_G, "MODS_ENABLED")'))
        self.assertEqual(lua.eval('#ModManager.mods'), 0)
        self.assertEqual(lua.eval('#ModManager.enabledmods'), 0)
        self.assertEqual(lua.eval('rawget(_G, "gold_count")'), 1)
        self.assertIn("R13 OK", lua.eval('rawget(_G, "said")'))

    def test_r13_frontend_vm_under_strict_stamps_menu_after_strings_load(self):
        lua = LuaRuntime()
        lua.execute('''
            rawset(_G, "MODS_ENABLED", false)
            rawset(_G, "IsInFrontEnd", function() return true end)
            rawset(_G, "TheNet", { IsDedicated = function() return false end })
            rawset(_G, "ModManager", {
                mods = {},
                enabledmods = {},
                LoadMods = function() end,
                GetPostInitFns = function() return {} end,
            })
            rawset(_G, "require", function(name)
                if name == "strings" then
                    rawset(_G, "STRINGS", { UI = { MAINSCREEN = { CREATE = "创建游戏" } } })
                end
                return true
            end)
            setmetatable(_G, {
                __index = function(_, k) error("variable '" .. tostring(k) .. "' is not declared", 2) end,
                __newindex = function(_, k, v) error("assign to undeclared variable '" .. tostring(k) .. "'", 2) end,
            })
        ''')
        lua.execute(self.generate("lua-loader"))
        lua.execute('require("strings"); ModManager:LoadMods()')
        create_label = lua.eval('STRINGS.UI.MAINSCREEN.CREATE')
        self.assertIn("创建游戏", create_label)
        self.assertIn("[R13 ok", create_label)
        self.assertEqual(lua.eval('#ModManager.mods'), 0)
        self.assertFalse(lua.eval('rawget(_G, "MODS_ENABLED")'))

    def generate_workshop(self, keys="11,13,08,01"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = subprocess.run([
                sys.executable, str(Path(__file__).with_name("build_overlay.py")),
                "--out", str(root / "out"),
                "--mode", "workshop",
                "--workshop", keys,
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            overlay = root / "out/atmosphere/contents/010090100E334000/romfs/scripts/globalvariableoverrides.lua"
            return overlay.read_text(encoding="utf-8")

    def test_r14_workshop_worldgen_and_frontend_are_strict_safe(self):
        script = self.generate_workshop("11,13,08,01")

        # 1) WorldGen VM: no TheNet, strict globals
        wg = LuaRuntime()
        wg.execute('''
            setmetatable(_G, {
                __index = function(_, k) error("variable '" .. tostring(k) .. "' is not declared", 2) end,
                __newindex = function(_, k, v) error("assign to undeclared variable '" .. tostring(k) .. "'", 2) end,
            })
        ''')
        wg.execute(script)
        self.assertFalse(wg.eval('rawget(_G, "MODS_ENABLED")'))

        # 2) Frontend VM: stamps [R14 4mods], does NOT run in-game mods
        fe = LuaRuntime()
        fe.execute('''
            rawset(_G, "IsInFrontEnd", function() return true end)
            rawset(_G, "TheNet", { IsDedicated = function() return false end })
            rawset(_G, "ModManager", { mods = {}, enabledmods = {}, LoadMods = function() end, GetPostInitFns = function() return {} end })
            rawset(_G, "require", function(name)
                if name == "strings" then
                    rawset(_G, "STRINGS", { UI = { MAINSCREEN = { CREATE = "创建游戏" } } })
                end
                return true
            end)
            setmetatable(_G, {
                __index = function(_, k) error("variable '" .. tostring(k) .. "' is not declared", 2) end,
                __newindex = function(_, k, v) error("assign to undeclared variable '" .. tostring(k) .. "'", 2) end,
            })
        ''')
        fe.execute(script)
        fe.execute('require("strings"); ModManager:LoadMods()')
        self.assertIn("[R17.1 4mods]", fe.eval('STRINGS.UI.MAINSCREEN.CREATE'))
        self.assertEqual(fe.eval('#ModManager.mods'), 0)

    def test_r14_workshop_real_mods_load_cleanly_on_server_and_client(self):
        script = self.generate_workshop("11,13,08,01")

        for is_dedicated, expected_summary in (
            (True, "R17 OK(3): Stack99,Tips,ShowMe"),
            (False, "R17 OK(4): Stack99,Minimap,Tips,ShowMe"),
        ):
            with self.subTest(is_dedicated=is_dedicated):
                lua = LuaWithoutLegacyArg() if is_dedicated else LuaRuntime()
                lua.execute('''
                    rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
                    rawset(_G, "IsInFrontEnd", function() return false end)
                    rawset(_G, "GetTime", function() return 10 end)
                    rawset(_G, "AllPlayers", {})
                    rawset(_G, "TheWorld", { ismastersim = true })
                    rawset(_G, "TheSim", { GetScreenSize = function() return 1280, 720 end, GetPersistentString = function() end })
                    rawset(_G, "STRINGS", { NAMES = {}, ACTIONS = {}, UI = { MAINSCREEN = { CREATE = "创建游戏" } } })
                    rawset(_G, "TUNING", {
                        STACK_SIZE_LARGEITEM = 10, STACK_SIZE_MEDITEM = 20,
                        STACK_SIZE_SMALLITEM = 40, STACK_SIZE_TINYITEM = 60, STACK_SIZE_PELLET = 120,
                        TOTAL_DAY_TIME = 480,
                    })
                    rawset(_G, "MOD_RPC", {})
                    rawset(_G, "KnownModIndex", {
                        savedata = { known_mods = {} },
                        IsModForceEnabled = function() return false end,
                    })
                    rawset(_G, "AddModRPCHandler", function(ns, name, fn)
                        local m = rawget(_G, "MOD_RPC")
                        m[ns] = m[ns] or {}
                        m[ns][name] = { namespace = ns, id = name, fn = fn }
                    end)
                    rawset(_G, "SendModRPCToServer", function() end)
                    rawset(_G, "AddUserCommand", function() end)
                    rawset(_G, "COMMAND_PERMISSION", { USER = 0 })
                    rawset(_G, "Class", function(base, ctor)
                        if type(base) == "function" then ctor = base; base = nil end
                        return { _ctor = ctor or function() end, _base = base }
                    end)
                    rawset(_G, "net_string", function() return { value = function() return "{}" end, set = function() end, set_local = function() end } end)
                    rawset(_G, "json", { encode = function() return "{}" end, decode = function() return { autolist = {}, manuallist = {} } end })
                    rawset(_G, "NUMBERFONT", "font")
                    rawset(_G, "ANCHOR_MIDDLE", 0)
                    rawset(_G, "BLENDMODE", { Premultiplied = 1, Additive = 2 })
                    rawset(_G, "CONTROL_MAP", 1)
                    rawset(_G, "CONTROL_CANCEL", 2)
                    rawset(_G, "CONTROL_MAP_ZOOM_IN", 3)
                    rawset(_G, "CONTROL_MAP_ZOOM_OUT", 4)
                    rawset(_G, "ModManager", {
                        mods = {},
                        enabledmods = {},
                        LoadMods = function(self)
                            assert(not rawget(_G, "MODS_ENABLED"))
                        end,
                        GetPostInitFns = function(self)
                            assert(#self.mods == 0 and #self.enabledmods == 0)
                            return {}
                        end,
                    })
                    local stubs = {
                        ["widgets/controls"] = { _ctor = function() end },
                        ["widgets/hoverer"] = { _ctor = function() end },
                        ["widgets/widget"] = { _ctor = function() end },
                        ["widgets/image"] = { _ctor = function() end },
                        ["widgets/imagebutton"] = { _ctor = function() end },
                        ["widgets/uianim"] = { _ctor = function() end },
                        ["widgets/text"] = { _ctor = function() end },
                        ["widgets/targetindicator"] = {},
                        ["widgets/mapwidget"] = { OnZoomIn = function() end, OnZoomOut = function() end },
                        ["screens/mapscreen"] = { OnControl = function() end },
                        ["prefabs/player_common"] = function(...) return { prefab = "wilson" } end,
                        ["easing"] = {},
                    }
                    rawset(_G, "require", function(name)
                        if name == "widgets/inventorybar" and rawget(_G, "TheNet"):IsDedicated() then
                            error("dedicated server must not require widgets/inventorybar")
                        end
                        if stubs[name] ~= nil then return stubs[name] end
                        return {}
                    end)
                    rawset(_G, "said", nil)
                ''')
                lua.execute(f'''
                    rawset(_G, "TheNet", {{
                        IsDedicated = function() return {"true" if is_dedicated else "false"} end,
                        GetIsServer = function() return {"true" if is_dedicated else "false"} end,
                        GetIsClient = function() return {"false" if is_dedicated else "true"} end,
                        GetDefaultPvpSetting = function() return false end,
                        GetServerGameMode = function() return "survival" end,
                    }})
                    local __declared = {{ ThePlayer = true }}
                    rawset(_G, "global", function(name) __declared[name] = true end)
                    setmetatable(_G, {{
                        __index = function(_, k)
                            if __declared[k] then return nil end
                            error("variable '" .. tostring(k) .. "' is not declared", 2)
                        end,
                        __newindex = function(t, k, v)
                            if __declared[k] then rawset(t, k, v); return end
                            error("assign to undeclared variable '" .. tostring(k) .. "'", 2)
                        end,
                    }})
                ''')
                lua.execute(script)
                lua.execute('ModManager:LoadMods()')
                # Verify 99 stack size applied
                self.assertEqual(lua.eval('TUNING.STACK_SIZE_SMALLITEM'), 99)
                self.assertEqual(lua.eval('TUNING.STACK_SIZE_LARGEITEM'), 99)
                # Verify RPCs registered cleanly on both server & client
                self.assertIsNotNone(lua.eval('MOD_RPC.Tips.Time'))
                self.assertIsNotNone(lua.eval('MOD_RPC.ShowMe.AOS'))
                self.assertIsNotNone(lua.eval('MOD_RPC.ShowMeSHint.Hint'))
                # Verify virtual require loads embedded scripts
                self.assertIsNotNone(lua.eval('require("components/tips")'))
                if not is_dedicated:
                    self.assertIsNotNone(lua.eval('require("widgets/minimapwidget")'))
                    self.assertIsNotNone(lua.eval('require("widgets/tipsbadge")'))
                # Verify world postinit runs ShowMe's showme_chs.lua without error
                lua.execute('''
                    local world_inst = { DoPeriodicTask = function() end, WatchWorldState = function() end }
                    for _, cb in ipairs(ModManager:GetPostInitFns("PrefabPostInit", "world")) do
                        cb(world_inst)
                    end
                    local player = {
                        IsValid = function() return true end,
                        DoTaskInTime = function(self, d, fn) fn() end,
                        AddComponent = function(self, c) require("components/" .. c) end,
                        components = { talker = { Say = function(self, m) rawset(_G, "said", m) end } },
                    }
                    for _, cb in ipairs(ModManager:GetPostInitFns("PlayerPostInit")) do
                        cb(player)
                    end
                ''')
                self.assertEqual(lua.eval('rawget(_G, "said")'), expected_summary)
                self.assertEqual(lua.eval('#ModManager.mods'), 0)
                self.assertEqual(lua.eval('#ModManager.enabledmods'), 0)
                self.assertFalse(lua.eval('rawget(_G, "MODS_ENABLED")'))

    def test_r15_tier2_asset_mods_copy_assets_and_load_without_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = subprocess.run([
                sys.executable, str(Path(__file__).with_name("build_overlay.py")),
                "--out", str(root / "out"),
                "--mode", "workshop",
                "--workshop", "11,13,08,01,02,05,07,10",
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            romfs = root / "out/atmosphere/contents/010090100E334000/romfs"
            self.assertFalse((romfs / "mods").exists())
            self.assertTrue((romfs / "images/status_bgs.xml").is_file())
            self.assertTrue((romfs / "images/mark_1.xml").is_file())
            self.assertTrue((romfs / "images/food_tags.xml").is_file())
            self.assertTrue((romfs / "images/back.xml").is_file())
            self.assertTrue((romfs / "anim/moon_waning_phases.zip").is_file())
            script = (romfs / "scripts/globalvariableoverrides.lua").read_text(encoding="utf-8")
            self.assertNotIn("_knownfoods_data", script)
            self.assertIn('self._name = "craftpot_kf"', script)

        for is_dedicated, expected_summary in (
            (True, "R17 OK(5): Stack99,Tips,ShowMe,Wormhole,5Slots"),
            (False, "R17 OK(8): Stack99,Minimap,Tips,ShowMe,Status,Wormhole,CraftPot,5Slots"),
        ):
            with self.subTest(is_dedicated=is_dedicated):
                lua = LuaWithoutLegacyArg() if is_dedicated else LuaRuntime()
                lua.execute('''
                    rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
                    rawset(_G, "IsInFrontEnd", function() return false end)
                    rawset(_G, "GetTime", function() return 10 end)
                    rawset(_G, "AllPlayers", {})
                    rawset(_G, "TheWorld", { ismastersim = true })
                    rawset(_G, "TheInput", {})
                    rawset(_G, "kleifileexists", function() return false end)
                    rawset(_G, "loaded_prefabs", {})
                    rawset(_G, "registered_assets", 0)
                    rawset(_G, "TheSim", {
                        GetGameID = function() return "DST" end,
                        GetScreenSize = function() return 1280, 720 end,
                        GetPersistentString = function() end,
                        LoadPrefabs = function(self, names)
                            for _, n in ipairs(names) do table.insert(rawget(_G, "loaded_prefabs"), n) end
                        end,
                    })
                    rawset(_G, "Asset", function(t, f, p) return { type = t, file = f, param = p } end)
                    rawset(_G, "Prefab", function(name, fn, assets) return { name = name, assets = assets or {} } end)
                    rawset(_G, "RegisterPrefabs", function(p)
                        rawset(_G, "registered_assets", rawget(_G, "registered_assets") + #(p.assets or {}))
                    end)
                    rawset(_G, "resolvefilepath", function(p) return p end)
                    rawset(_G, "STRINGS", { NAMES = {}, ACTIONS = {}, UI = { MAINSCREEN = { CREATE = "创建游戏" } } })
                    rawset(_G, "TUNING", {
                        STACK_SIZE_LARGEITEM = 10, STACK_SIZE_MEDITEM = 20,
                        STACK_SIZE_SMALLITEM = 40, STACK_SIZE_TINYITEM = 60, STACK_SIZE_PELLET = 120,
                        TOTAL_DAY_TIME = 480,
                    })
                    rawset(_G, "EQUIPSLOTS", { HANDS = "hands", HEAD = "head", BODY = "body", BEARD = "beard" })
                    rawset(_G, "EQUIPSLOT_IDS", { hands = 1, head = 2, body = 3, beard = 4 })
                    rawset(_G, "MOD_RPC", {})
                    rawset(_G, "KnownModIndex", {
                        savedata = {},
                        IsModForceEnabled = function() return false end,
                        IsModEnabled = function() error("modindex.lua:253: bad argument #1 to pairs (table expected, got nil)") end,
                        GetModsToLoad = function() error("modindex.lua:253: bad argument #1 to pairs (table expected, got nil)") end,
                        GetModInfo = function() return {} end,
                        GetModActualName = function() return nil end,
                    })
                    rawset(_G, "AddModRPCHandler", function(ns, name, fn)
                        local m = rawget(_G, "MOD_RPC")
                        m[ns] = m[ns] or {}
                        m[ns][name] = { namespace = ns, id = name, fn = fn }
                    end)
                    rawset(_G, "SendModRPCToServer", function() end)
                    rawset(_G, "AddUserCommand", function() end)
                    rawset(_G, "COMMAND_PERMISSION", { USER = 0 })
                    rawset(_G, "Class", function(base, ctor)
                        if type(base) == "function" then ctor = base; base = nil end
                        return { _ctor = ctor or function() end, _base = base }
                    end)
                    rawset(_G, "net_string", function() return { value = function() return "{}" end, set = function() end, set_local = function() end } end)
                    rawset(_G, "json", { encode = function() return "{}" end, decode = function() return { autolist = {}, manuallist = {} } end })
                    rawset(_G, "NUMBERFONT", "font")
                    rawset(_G, "BODYTEXTFONT", "font")
                    rawset(_G, "TALKINGFONT", "font")
                    rawset(_G, "ANCHOR_MIDDLE", 0)
                    rawset(_G, "BLENDMODE", { Premultiplied = 1, Additive = 2 })
                    rawset(_G, "CONTROL_MAP", 1)
                    rawset(_G, "CONTROL_CANCEL", 2)
                    rawset(_G, "CONTROL_MAP_ZOOM_IN", 3)
                    rawset(_G, "CONTROL_MAP_ZOOM_OUT", 4)
                    rawset(_G, "ModManager", {
                        mods = {},
                        enabledmods = {},
                        LoadMods = function() end,
                        RegisterPrefabs = function() end,
                        GetPostInitFns = function() return {} end,
                        GetPostInitData = function() return {} end,
                    })
                    local stubs = {
                        ["widgets/controls"] = { _ctor = function() end },
                        ["widgets/hoverer"] = { _ctor = function() end },
                        ["widgets/widget"] = { _ctor = function() end },
                        ["widgets/image"] = { _ctor = function() end },
                        ["widgets/imagebutton"] = { _ctor = function() end },
                        ["widgets/uianim"] = { _ctor = function() end },
                        ["widgets/text"] = { _ctor = function() end },
                        ["widgets/badge"] = { _ctor = function() end },
                        ["widgets/playerbadge"] = { _ctor = function() end },
                        ["widgets/inventorybar"] = { _ctor = function() end, Refresh = function() end, Rebuild = function() end },
                        ["widgets/targetindicator"] = {},
                        ["widgets/mapwidget"] = { OnZoomIn = function() end, OnZoomOut = function() end },
                        ["screens/mapscreen"] = { OnControl = function() end },
                        ["prefabs/player_common"] = function(...) return { prefab = "wilson" } end,
                        ["easing"] = {},
                        ["cooking"] = { recipes = { cookpot = {} }, ingredients = {} },
                    }
                    rawset(_G, "require", function(name)
                        if name == "widgets/inventorybar" and rawget(_G, "TheNet"):IsDedicated() then
                            error("dedicated server must not require widgets/inventorybar")
                        end
                        if stubs[name] ~= nil then return stubs[name] end
                        return {}
                    end)
                    rawset(_G, "said", nil)
                ''')
                lua.execute(f'''
                    rawset(_G, "TheNet", {{
                        IsDedicated = function() return {"true" if is_dedicated else "false"} end,
                        GetIsServer = function() return {"true" if is_dedicated else "false"} end,
                        GetIsClient = function() return {"false" if is_dedicated else "true"} end,
                        GetDefaultPvpSetting = function() return false end,
                        GetServerGameMode = function() return "survival" end,
                    }})
                    local __declared = {{ ThePlayer = true }}
                    rawset(_G, "global", function(name) __declared[name] = true end)
                    setmetatable(_G, {{
                        __index = function(_, k)
                            if __declared[k] then return nil end
                            error("variable '" .. tostring(k) .. "' is not declared", 2)
                        end,
                        __newindex = function(t, k, v)
                            if __declared[k] then rawset(t, k, v); return end
                            error("assign to undeclared variable '" .. tostring(k) .. "'", 2)
                        end,
                    }})
                ''')
                lua.execute(script)
                lua.execute('ModManager:LoadMods()')
                # LoadMods 阶段不抢跑调用 TheSim:LoadPrefabs
                self.assertEqual(lua.eval('rawget(_G, "registered_assets")'), 0)
                self.assertEqual(lua.eval('#rawget(_G, "loaded_prefabs")'), 0)
                lua.execute('ModManager:RegisterPrefabs()')
                lua.execute('''
                    local player = {
                        IsValid = function() return true end,
                        DoTaskInTime = function(self, d, fn) fn() end,
                        AddComponent = function(self, c) require("components/" .. c) end,
                        components = { talker = { Say = function(self, m) rawset(_G, "said", m) end } },
                    }
                    for _, cb in ipairs(ModManager:GetPostInitFns("PlayerPostInit")) do
                        cb(player)
                    end
                    -- 模拟服务端/客户端生成 wormhole，验证 components/wormhole_marks 不依赖 KnownModIndex/GetModConfigData
                    local wormhole = {
                        components = {},
                        AddComponent = function(self, c)
                            local cls = require("components/" .. c)
                            self.components[c] = cls
                        end,
                        ListenForEvent = function() end,
                    }
                    for _, cb in ipairs(ModManager:GetPostInitFns("PrefabPostInit", "wormhole")) do
                        cb(wormhole)
                    end
                    rawset(_G, "wormhole_marks_loaded", wormhole.components.wormhole_marks ~= nil)
                ''')
                self.assertEqual(lua.eval('rawget(_G, "said")'), expected_summary)
                self.assertTrue(lua.eval('rawget(_G, "wormhole_marks_loaded")'))
                # 验证与原版 world.lua/minimap.lua 一致的双层 ipairs 结构：{ { "images/mark_1.xml", ... } }
                lua.execute('''
                    local atlas_total = 0
                    for _, atlases in ipairs(ModManager:GetPostInitData("MinimapAtlases")) do
                        assert(type(atlases) == "table", "MinimapAtlases entry must be table")
                        for _, path in ipairs(atlases) do
                            assert(type(path) == "string", "atlas path must be string")
                            atlas_total = atlas_total + 1
                        end
                    end
                    rawset(_G, "atlas_total", atlas_total)
                ''')
                self.assertEqual(lua.eval('rawget(_G, "atlas_total")'), 22)
                if is_dedicated:
                    self.assertEqual(lua.eval('rawget(_G, "registered_assets")'), 0)
                    self.assertEqual(lua.eval('#rawget(_G, "loaded_prefabs")'), 0)
                else:
                    self.assertGreater(lua.eval('rawget(_G, "registered_assets")'), 20)
                    self.assertEqual(lua.eval('#rawget(_G, "loaded_prefabs")'), 1)
                self.assertEqual(lua.eval('EQUIPSLOTS.BEARD'), "beard")
                self.assertEqual(lua.eval('EQUIPSLOTS.BACK'), "back")
                self.assertEqual(lua.eval('EQUIPSLOTS.NECK'), "neck")
                self.assertEqual(lua.eval('EQUIPSLOT_IDS.back'), 5)
                self.assertEqual(lua.eval('EQUIPSLOT_IDS.neck'), 6)

    def test_r16_45slots_and_quickwork_load_cleanly_on_server_and_client(self):
        """验证 15_45InventorySlots（替代 10）与 16_QuickWork 在服务端和客户端均严格兼容。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("build_overlay.py")),
                    "--mode",
                    "workshop",
                    "--workshop",
                    "11,13,08,01,02,05,07,15,16",
                    "--out",
                    str(root / "out"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            romfs = root / "out/atmosphere/contents/010090100E334000/romfs"
            self.assertTrue((romfs / "images/inventory_bg.xml").is_file())
            self.assertTrue((romfs / "images/back.xml").is_file())
            self.assertTrue((romfs / "images/neck.xml").is_file())
            script = (romfs / "scripts/globalvariableoverrides.lua").read_text(encoding="utf-8")
            self.assertNotIn("_knownfoods_data", script)
            self.assertIn('self._name = "craftpot_kf"', script)

        for is_dedicated, expected_summary in (
            (True, "R17 OK(6): Stack99,Tips,ShowMe,Wormhole,45Slots,QuickWork"),
            (False, "R17 OK(9): Stack99,Minimap,Tips,ShowMe,Status,Wormhole,CraftPot,45Slots,QuickWork"),
        ):
            with self.subTest(is_dedicated=is_dedicated):
                lua = LuaWithoutLegacyArg() if is_dedicated else LuaRuntime()
                lua.execute('''
                    rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
                    rawset(_G, "IsInFrontEnd", function() return false end)
                    rawset(_G, "GetTime", function() return 10 end)
                    rawset(_G, "AllPlayers", {})
                    rawset(_G, "TheWorld", { ismastersim = true })
                    rawset(_G, "TheInput", {})
                    rawset(_G, "Profile", { GetIntegratedBackpack = function() return true end })
                    rawset(_G, "kleifileexists", function() return false end)
                    rawset(_G, "softresolvefilepath", function(p) return p end)
                    rawset(_G, "GetGameModeProperty", function() return false end)
                    rawset(_G, "Vector3", function(x, y, z) return { x = x, y = y, z = z } end)
                    rawset(_G, "makereadonly", function() end)
                    rawset(_G, "MAXITEMSLOTS", 15)
                    rawset(_G, "SCALEMODE_PROPORTIONAL", 1)
                    rawset(_G, "ANCHOR_BOTTOM", 2)
                    rawset(_G, "ActionHandler", setmetatable({}, {
                        __call = function(_, action, fn) return { action = action, deststate = fn } end,
                    }))
                    rawset(_G, "ACTIONS", {
                        PICK = { id = "PICK" }, TAKEITEM = { id = "TAKEITEM" },
                        HARVEST = { id = "HARVEST" }, PICKUP = { id = "PICKUP" },
                        BUILD = { id = "BUILD" }, REPAIR = { id = "REPAIR" },
                        COOK = { id = "COOK" }, SALT = { id = "SALT" },
                        PLANTSOIL = { id = "PLANTSOIL" }, PET = { id = "PET" },
                        CHOP = { id = "CHOP" }, MINE = { id = "MINE" },
                    })
                    rawset(_G, "FOODTYPE", { VEGGIE = "VEGGIE", MEAT = "MEAT" })
                    rawset(_G, "loaded_prefabs", {})
                    rawset(_G, "registered_assets", 0)
                    rawset(_G, "TheSim", {
                        GetGameID = function() return "DST" end,
                        GetScreenSize = function() return 1280, 720 end,
                        GetPersistentString = function() end,
                        LoadPrefabs = function(self, names)
                            for _, n in ipairs(names) do table.insert(rawget(_G, "loaded_prefabs"), n) end
                        end,
                    })
                    rawset(_G, "Asset", function(t, f, p) return { type = t, file = f, param = p } end)
                    rawset(_G, "Prefab", function(name, fn, assets) return { name = name, assets = assets or {} } end)
                    rawset(_G, "RegisterPrefabs", function(p)
                        rawset(_G, "registered_assets", rawget(_G, "registered_assets") + #(p.assets or {}))
                    end)
                    rawset(_G, "resolvefilepath", function(p) return p end)
                    rawset(_G, "STRINGS", { NAMES = {}, ACTIONS = {}, UI = { MAINSCREEN = { CREATE = "创建游戏" }, HUD = { INSPECT_SELF = "检查" } } })
                    rawset(_G, "TUNING", {
                        STACK_SIZE_LARGEITEM = 10, STACK_SIZE_MEDITEM = 20,
                        STACK_SIZE_SMALLITEM = 40, STACK_SIZE_TINYITEM = 60, STACK_SIZE_PELLET = 120,
                        TOTAL_DAY_TIME = 480,
                        EVERGREEN_CHOPS_NORMAL = 10,
                        ROCKS_MINE = 6,
                    })
                    rawset(_G, "EQUIPSLOTS", { HANDS = "hands", HEAD = "head", BODY = "body", BEARD = "beard" })
                    rawset(_G, "EQUIPSLOT_IDS", { hands = 1, head = 2, body = 3, beard = 4 })
                    rawset(_G, "MOD_RPC", {})
                    rawset(_G, "KnownModIndex", {
                        savedata = {},
                        IsModForceEnabled = function() return false end,
                        IsModEnabled = function() error("modindex.lua:253: bad argument #1 to pairs (table expected, got nil)") end,
                        GetModsToLoad = function() error("modindex.lua:253: bad argument #1 to pairs (table expected, got nil)") end,
                        GetModInfo = function() return {} end,
                        GetModActualName = function() return nil end,
                    })
                    rawset(_G, "AddModRPCHandler", function(ns, name, fn)
                        local m = rawget(_G, "MOD_RPC")
                        m[ns] = m[ns] or {}
                        m[ns][name] = { namespace = ns, id = name, fn = fn }
                    end)
                    rawset(_G, "SendModRPCToServer", function() end)
                    rawset(_G, "AddUserCommand", function() end)
                    rawset(_G, "COMMAND_PERMISSION", { USER = 0 })
                    rawset(_G, "Class", function(base, ctor)
                        if type(base) == "function" then ctor = base; base = nil end
                        return { _ctor = ctor or function() end, _base = base }
                    end)
                    rawset(_G, "net_string", function() return { value = function() return "{}" end, set = function() end, set_local = function() end } end)
                    rawset(_G, "net_entity", function(guid, name, evt) return { guid = guid, name = name, evt = evt } end)
                    rawset(_G, "json", { encode = function() return "{}" end, decode = function() return { autolist = {}, manuallist = {} } end })
                    rawset(_G, "NUMBERFONT", "font")
                    rawset(_G, "BODYTEXTFONT", "font")
                    rawset(_G, "TALKINGFONT", "font")
                    rawset(_G, "ANCHOR_MIDDLE", 0)
                    rawset(_G, "BLENDMODE", { Premultiplied = 1, Additive = 2 })
                    rawset(_G, "CONTROL_MAP", 1)
                    rawset(_G, "CONTROL_CANCEL", 2)
                    rawset(_G, "CONTROL_MAP_ZOOM_IN", 3)
                    rawset(_G, "CONTROL_MAP_ZOOM_OUT", 4)
                    rawset(_G, "ModManager", {
                        mods = {},
                        enabledmods = {},
                        LoadMods = function() end,
                        RegisterPrefabs = function() end,
                        GetPostInitFns = function() return {} end,
                        GetPostInitData = function() return {} end,
                    })
                    local inv_comp = { maxslots = 15, _ctor = function() end }
                    local inv_rep = { GetNumSlots = function() return 15 end }
                    rawset(_G, "_test_inv_comp", inv_comp)
                    local stubs = {
                        ["components/inventory"] = inv_comp,
                        ["components/inventory_replica"] = inv_rep,
                        ["util/sourcemodifierlist"] = function() return {} end,
                        ["widgets/controls"] = { _ctor = function() end },
                        ["widgets/hoverer"] = { _ctor = function() end },
                        ["widgets/widget"] = { _ctor = function() end },
                        ["widgets/image"] = { _ctor = function() end },
                        ["widgets/imagebutton"] = { _ctor = function() end },
                        ["widgets/uianim"] = { _ctor = function() end },
                        ["widgets/text"] = { _ctor = function() end },
                        ["widgets/badge"] = { _ctor = function() end },
                        ["widgets/playerbadge"] = { _ctor = function() end },
                        ["widgets/inventorybar"] = { _ctor = function() end, Refresh = function() end, Rebuild = function() end },
                        ["widgets/invslot"] = { _ctor = function() end },
                        ["widgets/equipslot"] = { _ctor = function() end },
                        ["widgets/itemtile"] = { _ctor = function() end },
                        ["widgets/hudcompass"] = { _ctor = function() end },
                        ["widgets/threeslice"] = { _ctor = function() end },
                        ["widgets/templates"] = {},
                        ["widgets/targetindicator"] = {},
                        ["widgets/mapwidget"] = { OnZoomIn = function() end, OnZoomOut = function() end },
                        ["screens/mapscreen"] = { OnControl = function() end },
                        ["prefabs/player_common"] = function(...) return { prefab = "wilson" } end,
                        ["easing"] = {},
                        ["cooking"] = { recipes = { cookpot = {} }, ingredients = {} },
                    }
                    rawset(_G, "require", function(name)
                        if name == "widgets/wx78moisturemeter" or name == "widgets/beefalowidget" then
                            error("2002-6065: must not require nonexistent Switch module " .. tostring(name))
                        end
                        if type(name) == "string" and name:sub(1, 8) == "widgets/" and rawget(_G, "TheNet"):IsDedicated() then
                            error("dedicated server must not require " .. name)
                        end
                        if stubs[name] ~= nil then return stubs[name] end
                        return {}
                    end)
                    rawset(_G, "said", nil)
                ''')
                lua.execute(f'''
                    rawset(_G, "TheNet", {{
                        IsDedicated = function() return {"true" if is_dedicated else "false"} end,
                        GetIsServer = function() return {"true" if is_dedicated else "false"} end,
                        GetIsClient = function() return {"false" if is_dedicated else "true"} end,
                        GetDefaultPvpSetting = function() return false end,
                        GetServerGameMode = function() return "survival" end,
                    }})
                    local __declared = {{ ThePlayer = true }}
                    rawset(_G, "global", function(name) __declared[name] = true end)
                    setmetatable(_G, {{
                        __index = function(_, k)
                            if __declared[k] then return nil end
                            error("variable '" .. tostring(k) .. "' is not declared", 2)
                        end,
                        __newindex = function(t, k, v)
                            if __declared[k] then rawset(t, k, v); return end
                            error("assign to undeclared variable '" .. tostring(k) .. "'", 2)
                        end,
                    }})
                ''')
                lua.execute(script)
                lua.execute('ModManager:LoadMods(); ModManager:RegisterPrefabs()')
                lua.execute('''
                    local player = {
                        IsValid = function() return true end,
                        DoTaskInTime = function(self, d, fn) fn() end,
                        AddComponent = function(self, c) require("components/" .. c) end,
                        components = { talker = { Say = function(self, m) rawset(_G, "said", m) end } },
                    }
                    for _, cb in ipairs(ModManager:GetPostInitFns("PlayerPostInit")) do
                        cb(player)
                    end
                    -- 触发 wilson stategraph postinit，验证 QuickWork 的 AddStategraphActionHandler 已生效
                    local sg = { actionhandlers = {}, states = {} }
                    for _, cb in ipairs(ModManager:GetPostInitFns("StategraphPostInit", "wilson")) do
                        cb(sg)
                    end
                    rawset(_G, "pick_handler_set", sg.actionhandlers[ACTIONS.PICK] ~= nil)
                    rawset(_G, "harvest_handler_set", sg.actionhandlers[ACTIONS.HARVEST] ~= nil)
                ''')
                self.assertEqual(lua.eval('rawget(_G, "said")'), expected_summary)
                self.assertEqual(lua.eval('rawget(_G, "_test_inv_comp").maxslots'), 45)
                self.assertEqual(lua.eval('TUNING.EVERGREEN_CHOPS_NORMAL'), 3)
                self.assertEqual(lua.eval('TUNING.ROCKS_MINE'), 2)
                self.assertTrue(lua.eval('rawget(_G, "pick_handler_set")'))
                self.assertTrue(lua.eval('rawget(_G, "harvest_handler_set")'))
                self.assertEqual(lua.eval('EQUIPSLOTS.BEARD'), "beard")
                self.assertEqual(lua.eval('EQUIPSLOT_IDS.back'), 5)
                self.assertEqual(lua.eval('EQUIPSLOT_IDS.neck'), 6)

    def test_r17_lite_status_and_lite_hp_work_on_server_and_client(self):
        """验证纯 Lua 17_SwitchLiteStatus 和 18_SwitchLiteHP 在严格模式与真实 Lua 5.1 下完整工作。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("build_overlay.py")),
                    "--mode",
                    "workshop",
                    "--workshop",
                    "11,13,08,01,05,07,15,16,17,18",
                    "--out",
                    str(root / "out"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            script = (
                root / "out/atmosphere/contents/010090100E334000/romfs/scripts/globalvariableoverrides.lua"
            ).read_text(encoding="utf-8")

        lua = LuaRuntime()
        lua.execute('''
            rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
            rawset(_G, "IsInFrontEnd", function() return false end)
            rawset(_G, "GetTime", function() return 10 end)
            rawset(_G, "AllPlayers", {})
            rawset(_G, "TheWorld", { ismastersim = true, state = { season = "autumn", remainingdaysinseason = 18.2 } })
            rawset(_G, "TheInput", {})
            rawset(_G, "Profile", { GetIntegratedBackpack = function() return true end })
            rawset(_G, "kleifileexists", function() return false end)
            rawset(_G, "softresolvefilepath", function(p) return p end)
            rawset(_G, "GetGameModeProperty", function() return false end)
            rawset(_G, "Vector3", function(x, y, z) return { x = x, y = y, z = z } end)
            rawset(_G, "makereadonly", function() end)
            rawset(_G, "MAXITEMSLOTS", 15)
            rawset(_G, "SCALEMODE_PROPORTIONAL", 1)
            rawset(_G, "ANCHOR_BOTTOM", 2)
            rawset(_G, "ActionHandler", setmetatable({}, { __call = function(_, a, f) return { action = a, deststate = f } end }))
            rawset(_G, "ACTIONS", { PICK = { id = "PICK" }, CHOP = { id = "CHOP" }, MINE = { id = "MINE" } })
            rawset(_G, "FOODTYPE", { MEAT = "MEAT" })
            rawset(_G, "TheSim", { GetGameID = function() return "DST" end, GetScreenSize = function() return 1280, 720 end, GetPersistentString = function() end, LoadPrefabs = function() end })
            rawset(_G, "Asset", function(t, f, p) return { type = t, file = f, param = p } end)
            rawset(_G, "Prefab", function(n, fn, a) return { name = n, assets = a or {} } end)
            rawset(_G, "RegisterPrefabs", function() end)
            rawset(_G, "resolvefilepath", function(p) return p end)
            rawset(_G, "STRINGS", { NAMES = {}, ACTIONS = {}, UI = { MAINSCREEN = { CREATE = "创建游戏" }, HUD = { INSPECT_SELF = "检查" } } })
            rawset(_G, "TUNING", { STACK_SIZE_LARGEITEM=10, STACK_SIZE_MEDITEM=20, STACK_SIZE_SMALLITEM=40, STACK_SIZE_TINYITEM=60, STACK_SIZE_PELLET=120, TOTAL_DAY_TIME=480, EVERGREEN_CHOPS_NORMAL=10, ROCKS_MINE=6 })
            rawset(_G, "EQUIPSLOTS", { HANDS="hands", HEAD="head", BODY="body", BEARD="beard" })
            rawset(_G, "EQUIPSLOT_IDS", { hands=1, head=2, body=3, beard=4 })
            rawset(_G, "MOD_RPC", {})
            rawset(_G, "CLIENT_MOD_RPC", {})
            rawset(_G, "KnownModIndex", { savedata={}, IsModForceEnabled=function() return false end, GetModActualName=function() return nil end })
            rawset(_G, "AddModRPCHandler", function(ns, name, fn)
                local m = rawget(_G, "MOD_RPC"); m[ns] = m[ns] or {}; m[ns][name] = { fn = fn }
            end)
            rawset(_G, "AddClientModRPCHandler", function(ns, name, fn)
                local m = rawget(_G, "CLIENT_MOD_RPC"); m[ns] = m[ns] or {}; m[ns][name] = { fn = fn }
            end)
            rawset(_G, "SendModRPCToServer", function() end)
            rawset(_G, "SendModRPCToClient", function(rpc, _target, ...)
                if rpc and rpc.fn then rpc.fn(...) end
            end)
            rawset(_G, "AddUserCommand", function() end)
            rawset(_G, "COMMAND_PERMISSION", { USER = 0 })
            rawset(_G, "Class", function(b, c) if type(b)=="function" then c=b; b=nil end return {_ctor=c or function() end} end)
            rawset(_G, "net_string", function() return { value=function() return "{}" end, set=function() end, set_local=function() end } end)
            rawset(_G, "net_entity", function(g, n, e) return { guid=g, name=n, evt=e } end)
            rawset(_G, "json", { encode=function() return "{}" end, decode=function() return {autolist={},manuallist={}} end })
            rawset(_G, "NUMBERFONT", "nf"); rawset(_G, "BODYTEXTFONT", "bf"); rawset(_G, "TALKINGFONT", "tf")
            rawset(_G, "ANCHOR_MIDDLE", 0); rawset(_G, "BLENDMODE", { Premultiplied=1, Additive=2 })
            rawset(_G, "CONTROL_MAP", 1); rawset(_G, "CONTROL_CANCEL", 2); rawset(_G, "CONTROL_MAP_ZOOM_IN", 3); rawset(_G, "CONTROL_MAP_ZOOM_OUT", 4)
            rawset(_G, "ModManager", { mods={}, enabledmods={}, LoadMods=function() end, RegisterPrefabs=function() end, GetPostInitFns=function() return {} end, GetPostInitData=function() return {} end })
            rawset(_G, "TheNet", { IsDedicated=function() return false end, GetIsServer=function() return true end, GetIsClient=function() return true end, GetDefaultPvpSetting=function() return false end, GetServerGameMode=function() return "survival" end })

            local function make_text()
                local obj = { str = "", set_pos = nil }
                function obj:SetPosition(x, y, z) self.set_pos = {x, y, z} end
                function obj:SetColour() end
                function obj:SetString(s) self.str = s end
                return obj
            end
            local TextCls = setmetatable({ _ctor = function() end }, { __call = function() return make_text() end })
            local StatusCls = { _ctor = function(self)
                self.owner = { IsValid = function() return true end, GetTemperature = function() return 36.4 end }
                self.inst = { DoPeriodicTask = function() end }
                function self:AddChild(c) return c end
            end }
            rawset(_G, "_test_status_cls", StatusCls)
            local stubs = {
                ["components/inventory"] = { maxslots = 15, _ctor = function() end },
                ["components/inventory_replica"] = { GetNumSlots = function() return 15 end },
                ["util/sourcemodifierlist"] = function() return {} end,
                ["widgets/controls"] = { _ctor = function() end },
                ["widgets/hoverer"] = { _ctor = function() end },
                ["widgets/widget"] = { _ctor = function() end },
                ["widgets/image"] = { _ctor = function() end },
                ["widgets/imagebutton"] = { _ctor = function() end },
                ["widgets/uianim"] = { _ctor = function() end },
                ["widgets/text"] = TextCls,
                ["widgets/badge"] = { _ctor = function() end },
                ["widgets/statusdisplays"] = StatusCls,
                ["widgets/inventorybar"] = { _ctor = function() end, Refresh = function() end, Rebuild = function() end },
                ["widgets/invslot"] = { _ctor = function() end },
                ["widgets/equipslot"] = { _ctor = function() end },
                ["widgets/itemtile"] = { _ctor = function() end },
                ["widgets/hudcompass"] = { _ctor = function() end },
                ["widgets/threeslice"] = { _ctor = function() end },
                ["widgets/templates"] = {},
                ["widgets/targetindicator"] = {},
                ["widgets/mapwidget"] = { OnZoomIn = function() end, OnZoomOut = function() end },
                ["screens/mapscreen"] = { OnControl = function() end },
                ["prefabs/player_common"] = function() return { prefab = "wilson" } end,
                ["cooking"] = { recipes = { cookpot = {} }, ingredients = {} },
            }
            rawset(_G, "require", function(n) return stubs[n] or {} end)
        ''')
        lua.execute(script)
        lua.execute('ModManager:LoadMods()')
        lua.execute('''
            -- 1. 触发 LiteStatus 的 StatusDisplays 构造
            local st = {}
            rawget(_G, "_test_status_cls")._ctor(st)
            rawset(_G, "lite_temp", st._dst_temp_txt.str)
            rawset(_G, "lite_season", st._dst_season_txt.str)

            -- 2. 触发 LiteHP：服务端 healthdelta -> ClientModRPC -> 生物头顶 Label
            local mob_lbl = { text = "", enabled = false }
            function mob_lbl:SetFont() end
            function mob_lbl:SetFontSize() end
            function mob_lbl:SetWorldOffset() end
            function mob_lbl:SetColour() end
            function mob_lbl:SetText(t) self.text = t end
            function mob_lbl:Enable(e) self.enabled = e end

            local listeners = {}
            local mob = {
                Network = {},
                IsValid = function() return true end,
                HasTag = function() return false end,
                ListenForEvent = function(self, ev, fn) listeners[ev] = fn end,
                DoTaskInTime = function() return { Cancel = function() end } end,
                components = { combat = {}, health = { currenthealth = 180, maxhealth = 300 } },
                entity = { AddLabel = function() return mob_lbl end },
            }
            mob.entity.AddLabel = function() mob.Label = mob_lbl; return mob_lbl end
            for _, cb in ipairs(ModManager:GetPostInitFns("ComponentPostInit", "health")) do
                cb(mob.components.health, mob)
            end
            listeners["healthdelta"](mob)
            rawset(_G, "mob_hp_text", mob_lbl.text)
            rawset(_G, "mob_hp_enabled", mob_lbl.enabled)
        ''')
        self.assertEqual(lua.eval('rawget(_G, "lite_temp")'), "体温: 36°")
        self.assertEqual(lua.eval('rawget(_G, "lite_season")'), "秋季 剩19天")
        self.assertEqual(lua.eval('rawget(_G, "mob_hp_text")'), "[======----] 180/300")
        self.assertTrue(lua.eval('rawget(_G, "mob_hp_enabled")'))

    def test_r17_1_stack99_replica_exceeds_64_and_backpack_overflow_server_vs_client(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("build_overlay.py")),
                    "--mode",
                    "workshop",
                    "--workshop",
                    "11,15",
                    "--out",
                    str(root / "out"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            script = (
                root
                / "out/atmosphere/contents/010090100E334000/romfs/scripts/globalvariableoverrides.lua"
            ).read_text(encoding="utf-8")

        # 1. 验证服务端：stackable_replica 突破 64 上限；inventory:GetOverflowContainer 返回 components.container（非 replica）且 Equip 触发 setoverflow
        srv = LuaRuntime(unpack_returned_tuples=True)
        srv.execute('''
            rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
            rawset(_G, "MODS_ENABLED", false)
            rawset(_G, "IsInFrontEnd", function() return false end)
            rawset(_G, "TUNING", {
                STACK_SIZE_LARGEITEM = 10,
                STACK_SIZE_MEDITEM = 20,
                STACK_SIZE_SMALLITEM = 40,
                STACK_SIZE_TINYITEM = 60,
                STACK_SIZE_PELLET = 120,
            })
            rawset(_G, "MAXITEMSLOTS", 15)
            rawset(_G, "EQUIPSLOTS", { HANDS = "hands", HEAD = "head", BODY = "body", BEARD = "beard" })
            rawset(_G, "EQUIPSLOT_IDS", { hands = 1, head = 2, body = 3, beard = 4 })
            rawset(_G, "GetGameModeProperty", function() return false end)
            rawset(_G, "makereadonly", function() end)
            rawset(_G, "softresolvefilepath", function(p) return p end)
            rawset(_G, "STRINGS", { UI = { HUD = {}, MAINSCREEN = { CREATE = "创建游戏" } } })
            rawset(_G, "TheNet", {
                GetIsServer = function() return true end,
                IsDedicated = function() return true end,
                GetIsClient = function() return false end,
            })
            rawset(_G, "TheWorld", { ismastersim = true })
            rawset(_G, "TheSim", { GetGameID = function() return "DST" end, LoadPrefabs = function() end })
            rawset(_G, "Asset", function(t, f, p) return { type = t, file = f, param = p } end)
            rawset(_G, "Prefab", function(n, fn, a) return { name = n, assets = a or {} } end)
            rawset(_G, "RegisterPrefabs", function() end)
            rawset(_G, "net_entity", function() return { value = function() return nil end, set = function() end } end)
            rawset(_G, "net_ushortint", function(guid, name, ev)
                local val = 0
                return {
                    _ev = ev,
                    value = function() return val end,
                    set = function(_, v) val = v end,
                }
            end)
            -- 模拟旧版 6-bit net_smallbyte 的 stackable_replica 类（最大仅支持 64）
            local StackableReplica = {}
            StackableReplica.__index = StackableReplica
            StackableReplica._ctor = function(self, inst)
                self.inst = inst
                self._smallbyte = 0
            end
            function StackableReplica:SetStackSize(sz)
                assert(sz <= 64, "vanilla 6-bit net_smallbyte overflow: " .. tostring(sz))
                self._smallbyte = sz - 1
            end
            function StackableReplica:StackSize()
                return self._smallbyte + 1
            end
            function StackableReplica:SetMaxSize(mz)
                error("STACK_SIZE_CODES nil for " .. tostring(mz))
            end
            function StackableReplica:MaxSize()
                return 40
            end
            function StackableReplica:OriginalMaxSize()
                return 40
            end
            package.loaded["components/stackable_replica"] = StackableReplica
            package.loaded["components/inventory"] = {}
            package.loaded["components/inventory_replica"] = { GetNumSlots = function() return 15 end }
            package.loaded["util/sourcemodifierlist"] = setmetatable({}, { __call = function() return {} end })
            rawset(_G, "ModManager", { LoadMods = function() end, GetPostInitFns = function() return {} end })
        ''')
        srv.execute(script)
        srv.execute('''
            ModManager:LoadMods(false)

            -- 1a. 构造 stackable_replica 实例并验证 65 / 99 不截断不崩
            local StackableReplica = require("components/stackable_replica")
            local rep = setmetatable({}, StackableReplica)
            StackableReplica._ctor(rep, { GUID = 101 })
            rep:SetMaxSize(99)
            rep:SetStackSize(65)
            rawset(_G, "srv_stack_65", rep:StackSize())
            rep:SetStackSize(99)
            rawset(_G, "srv_stack_99", rep:StackSize())
            rawset(_G, "srv_max_99", rep:MaxSize())

            -- 1b. 验证服务端 inventory:GetOverflowContainer 返回 components.container（非 replica）且 Equip 触发 setoverflow
            local server_cont = { canbeopened = true, slots = {}, numslots = 8, is_server_component = true }
            local replica_cont = { is_client_replica = true }
            local backpack = {
                prefab = "backpack",
                components = { equippable = { equipslot = EQUIPSLOTS.BACK }, container = server_cont },
                replica = { container = replica_cont },
            }
            local pushed_overflow = nil
            local inv = {
                ignoreoverflow = false,
                equipslots = {},
                inst = {
                    PushEvent = function(_, ev, data)
                        if ev == "setoverflow" then pushed_overflow = data.overflow end
                    end,
                },
                GetEquippedItem = function(self, slot) return self.equipslots[slot] end,
                Equip = function(self, item)
                    self.equipslots[item.components.equippable.equipslot] = item
                    return true
                end,
            }
            for _, cb in ipairs(ModManager:GetPostInitFns("ComponentPostInit", "inventory")) do
                cb(inv)
            end
            inv:Equip(backpack)
            local ov = inv:GetOverflowContainer()
            rawset(_G, "srv_ov_is_component", ov == server_cont)
            rawset(_G, "srv_pushed_overflow", pushed_overflow == backpack)
        ''')
        self.assertEqual(srv.eval('rawget(_G, "srv_stack_65")'), 65)
        self.assertEqual(srv.eval('rawget(_G, "srv_stack_99")'), 99)
        self.assertEqual(srv.eval('rawget(_G, "srv_max_99")'), 99)
        self.assertTrue(srv.eval('rawget(_G, "srv_ov_is_component")'))
        self.assertTrue(srv.eval('rawget(_G, "srv_pushed_overflow")'))

        # 2. 验证客户端：inventory_classified:GetOverflowContainer 返回 item.replica.container
        cli = LuaRuntime(unpack_returned_tuples=True)
        cli.execute('''
            rawset(_G, "unpack", rawget(_G, "unpack") or table.unpack)
            rawset(_G, "MODS_ENABLED", false)
            rawset(_G, "IsInFrontEnd", function() return false end)
            rawset(_G, "TUNING", {
                STACK_SIZE_LARGEITEM = 10,
                STACK_SIZE_MEDITEM = 20,
                STACK_SIZE_SMALLITEM = 40,
                STACK_SIZE_TINYITEM = 60,
                STACK_SIZE_PELLET = 120,
            })
            rawset(_G, "MAXITEMSLOTS", 15)
            rawset(_G, "EQUIPSLOTS", { HANDS = "hands", HEAD = "head", BODY = "body", BEARD = "beard" })
            rawset(_G, "EQUIPSLOT_IDS", { hands = 1, head = 2, body = 3, beard = 4 })
            rawset(_G, "GetGameModeProperty", function() return false end)
            rawset(_G, "makereadonly", function() end)
            rawset(_G, "softresolvefilepath", function(p) return p end)
            rawset(_G, "Vector3", function(x, y, z) return { x = x, y = y, z = z } end)
            rawset(_G, "SCALEMODE_PROPORTIONAL", 1)
            rawset(_G, "TALKINGFONT", "talking")
            rawset(_G, "ANCHOR_BOTTOM", 2)
            rawset(_G, "STRINGS", { UI = { HUD = {}, MAINSCREEN = { CREATE = "创建游戏" } } })
            rawset(_G, "TheInput", { ControllerAttached = function() return true end })
            rawset(_G, "ThePlayer", nil)
            rawset(_G, "Profile", { GetIntegratedBackpack = function() return true end })
            rawset(_G, "TheNet", {
                GetIsServer = function() return false end,
                IsDedicated = function() return false end,
                GetIsClient = function() return true end,
            })
            rawset(_G, "TheWorld", { ismastersim = false })
            rawset(_G, "TheSim", { GetGameID = function() return "DST" end, LoadPrefabs = function() end })
            rawset(_G, "Asset", function(t, f, p) return { type = t, file = f, param = p } end)
            rawset(_G, "Prefab", function(n, fn, a) return { name = n, assets = a or {} } end)
            rawset(_G, "RegisterPrefabs", function() end)
            rawset(_G, "net_entity", function() return { value = function() return nil end } end)
            rawset(_G, "net_ushortint", function()
                local val = 0
                return { value = function() return val end, set = function(_, v) val = v end }
            end)
            package.loaded["components/stackable_replica"] = { _ctor = function(self, inst) self.inst = inst end }
            package.loaded["components/inventory"] = {}
            package.loaded["components/inventory_replica"] = { GetNumSlots = function() return 15 end }
            package.loaded["widgets/inventorybar"] = {}
            package.loaded["widgets/invslot"] = {}
            package.loaded["widgets/image"] = {}
            package.loaded["widgets/widget"] = {}
            package.loaded["widgets/equipslot"] = {}
            package.loaded["widgets/itemtile"] = {}
            package.loaded["widgets/text"] = {}
            package.loaded["widgets/hudcompass"] = {}
            package.loaded["widgets/threeslice"] = {}
            package.loaded["widgets/templates"] = {}
            package.loaded["util/sourcemodifierlist"] = setmetatable({}, { __call = function() return {} end })
            rawset(_G, "ModManager", { LoadMods = function() end, GetPostInitFns = function() return {} end })
        ''')
        cli.execute(script)
        cli.execute('''
            ModManager:LoadMods(false)
            local replica_cont = { is_client_replica = true, GetNumSlots = function() return 8 end }
            local cli_backpack = { prefab = "backpack", components = {}, replica = { container = replica_cont } }
            local inv_cls = {
                GUID = 202,
                ignoreoverflow = false,
                _items = {},
                GetEquippedItem = function(inst, slot)
                    if slot == EQUIPSLOTS.BACK then return cli_backpack end
                    return nil
                end,
            }
            for _, cb in ipairs(ModManager:GetPostInitFns("PrefabPostInit", "inventory_classified")) do
                cb(inv_cls)
            end
            rawset(_G, "cli_ov_is_replica", inv_cls:GetOverflowContainer() == replica_cont)
            rawset(_G, "cli_slots_len", #inv_cls._items)
        ''')
        self.assertTrue(cli.eval('rawget(_G, "cli_ov_is_replica")'))
        self.assertEqual(cli.eval('rawget(_G, "cli_slots_len")'), 45)


if __name__ == "__main__":
    unittest.main()

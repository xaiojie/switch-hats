# Switch《饥荒联机版》（DST）多 Mod 移植与构建工具

面向 Switch 版《饥荒联机版》（Title ID `010090100E334000`）的 LayeredFS Mod 打包、Switch 兼容性修补与 FTP 推送工具。

当前版本为 **R17.1（10 Mod 整合包）**，已在 Switch OLED（固件 22.5.0 / Atmosphere 1.12.1 / 文件型 emuMMC）实机验证运行：通过只覆盖单脚本 `scripts/globalvariableoverrides.lua` 并保持 `MODS_ENABLED=false`，彻底绕过 Switch 渲染线程 `0x4A8` 原生崩溃与 `nn::fs` 沙箱中止，同时支持启动直进离线模式（跳过任天堂在线验证报错弹窗）。

> 早期 11 轮崩溃排查与反汇编历史归档见 [STATUS-2026-10-29.md](STATUS-2026-10-29.md) 与 [INVESTIGATION.md](INVESTIGATION.md)。

---

## 当前 R17.1 整合包（10 个 Mod）

通过 `--mode workshop --workshop 11,13,08,01,05,07,15,16,17,18` 一键构建：

| 编号 | 名称 | 来源 | Switch 适配要点 |
| --- | --- | --- | --- |
| `11` | Increased Stack size (99) | Workshop `374550642` | 堆叠上限提升至 99；在服务端与客户端对称扩展 `stackable_replica`（16-bit `net_ushortint`），修复 Switch 原版 6-bit `net_smallbyte` 超过 64 截断/消失问题 |
| `13` | Minimap HUD | Workshop `345692228` | 右上角常驻小地图 |
| `08` | Tips | Workshop `1898292532` | 猎狗 / BOSS 袭击倒计时提示 |
| `01` | Show Me (Origin) | Workshop `666155465` | 适配 Switch 手柄焦点悬浮显示中文属性（食物/腐烂/伤害/护甲等），修复文字跳动，剔除“未知”“-没有绑定-”冗余行 |
| `05` | Wormhole Marks | Workshop `362175979` | 虫洞同色配对标记；修复 `GetPostInitData("MinimapAtlases")` 嵌套表结构 |
| `07` | Craft Pot | Workshop `727774324` | 烹饪锅配方与产物预览；`knownfoods` 改为纯内存以规避 Switch `save:/` 64 字节文件名上限 |
| `15` | 45 Inventory Slots + 5 Equip Slots | Workshop `3075429483` | 45 格物品栏 + 5 格装备栏（内置背包/护符槽），`0.90` 居中缩放与原版贴图图标适配掌机屏幕；修复服务端/客户端 `GetOverflowContainer` 分离与 `BACK` 槽 `setoverflow` 触发 |
| `16` | Quick Work | Workshop `1200745268` | 快速采集/收获/建造 + 快速砍树/挖矿（兼容旧存档里已生成的树和石头） |
| `17` | LiteStatus（精简综合状态） | 内置纯 Lua | 替代 `Combined Status`：徽章下方常驻具体数值 + 体温（冷蓝/热红）与季节剩余天数，零贴图零原生崩溃 |
| `18` | LiteHP（精简生物血条） | 内置纯 Lua | 替代 `Simple Health Bar`：攻击生物后头顶弹出彩色 `[======----] 当前/上限` 血条，8 秒脱战或击杀后自动隐藏 |

此外，Loader 内置 **启动直进离线模式** Hook（拦截主菜单登录按钮触发离线流程，跳过 `2123-0011` / `2124-0041` 网络校验报错弹窗）。

---

## 核心技术要点（Switch 实机验证过的硬限制）

1. **禁止全局开启 `MODS_ENABLED`**：改为覆盖 `scripts/globalvariableoverrides.lua`，保持 `MODS_ENABLED=false`，通过局部加载器内联加载并给 `runmodfn` 显式补齐 Lua 5.1 变参表，避免 `RenderThread` 处 `0x4A8 (PC +0x8ae4)` 崩溃。
2. **禁止裸路径文件探测与 `io.open`**：
   - `io.open("sdmc:/...")` 会触发 `2002-6004 (ResultNotMounted)` 原生中止。
   - 缺失模块的 `require(...)`、裸路径 `kleifileexists(...)` 或 `TheSim:LoadPrefabs({"MOD_..."})` 会回落到无 `rom:/` 前缀的 C `fopen`，触发 `2002-6065 (ResultInvalidMountName)` 崩溃（这也是弃用原版 `02_CombinedStatus`、`06_SimpleHealthBar`、改写纯 Lua `17`/`18` 的原因）。
3. **规避 `save:/` 64 字节文件名限制**：超长持久化文件名会触发 `2002-6003 (ResultTooLongPath)`，因此将 `CraftPot` 的 `knownfoods` 改为纯内存。
4. **每次改大小必须清理 `romfs_metadata.bin`**：Atmosphere 会缓存 LayeredFS 文件字节数，未清理会导致脚本尾部被截断。`push_ftp.py` 已在上传后自动删除 `/atmosphere/contents/010090100E334000/romfs_metadata.bin`（需先关闭游戏再推送）。
5. **突破 6-bit 堆叠网络上限**：Switch 版 `components/stackable_replica.lua` 仅用单个 6-bit `net_smallbyte`（最大 64）同步数量，单纯改 `TUNING.STACK_SIZE_*` 会导致超过 64 后拾取物品合并消失。R17.1 在服务端与客户端对称添加 16-bit `net_ushortint` 网络变量，支持最高 65535 堆叠同步。

---

## 构建、测试与推送

### 1. 准备第三方工坊 Mod（本地目录，不入库）

将所需的 Steam 创意工坊 Mod（AppID `322330`）按编号放在 `research/dst-mods/workshop-mods/` 下（目录已被 `.gitignore` 忽略），保持源码原样不动，所有 Switch 补丁均在 [build_overlay.py](build_overlay.py) 内集中注入。

### 2. 运行离线单元测试（真实 Lua 5.1 运行时）

```bash
cd research/dst-mods
uv run --offline --with lupa python -m unittest discover -v
```

### 3. 构建 R17.1 覆盖层

```bash
python3 build_overlay.py --mode workshop --workshop 11,13,08,01,05,07,15,16,17,18
```

产物生成在 `research/dst-mods/overlay/`（已被 `.gitignore` 忽略）。

### 4. 推送到 Switch（含 SHA256 回读校验 + 自动清理旧缓存）

支持两种 FTP 方式（`push_ftp.py` 已兼容 `MLSD` 与 `ftpsrv` 的 `LIST` 回退）：

```bash
# 方式 A：通过后台常驻 sys-ftp（ftpsrv 1.2.2，端口 5001，无需切出桌面）
python3 push_ftp.py 192.168.10.13 --port 5001

# 方式 B：通过 Switch Link 内置 FTP（端口 5000，支持自动发现主机 IP）
python3 push_ftp.py
```

推送完成后**完全关闭并重新打开《饥荒联机版》**即可生效。

### 5. 卸载覆盖层

```bash
python3 push_ftp.py 192.168.10.13 --port 5001 --remove
```

仅移除 `/atmosphere/contents/010090100E334000/` 下的覆盖层，不影响游戏本体与存档。

---

## 目录文件说明

| 文件 | 作用 |
| --- | --- |
| [build_overlay.py](build_overlay.py) | 核心构建器：支持 `workshop` 多 Mod 打包、Switch 补丁注入与内置纯 Lua Mod（`17`/`18`） |
| [push_ftp.py](push_ftp.py) | FTP 推送与卸载工具：支持 `ftpsrv` / Switch Link、远端清单核对、SHA256 回读校验、自动删除 `romfs_metadata.bin` |
| [find_switch.py](find_switch.py) | 局域网 Switch IP 自动发现工具 |
| [test_build_overlay.py](test_build_overlay.py) | 基于 `lupa`（Lua 5.1）的构建与运行时行为单元测试（20 项） |
| [test_push_ftp.py](test_push_ftp.py) | FTP 推送逻辑单元测试 |
| [STATUS-2026-10-29.md](STATUS-2026-10-29.md) / [INVESTIGATION.md](INVESTIGATION.md) | 早期崩溃排查与反汇编历史记录 |

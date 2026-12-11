# bilipc-dev

为哔哩哔哩 PC 客户端一键开启「开发者模式」的 Python 工具，Windows 专用，单文件、零第三方依赖，跑一次就持久生效。

配置按客户端自己的 `conf v10` 格式（AES-256-CBC + PBKDF2-SHA512）原样加密写回，客户端重启后会保留，不需要常驻进程，也不需要每次启动前再跑一遍。

## 特性

- 自动探测安装位置：注册表卸载信息 → 常见安装目录 → 全盘浅层扫描，无需手动指定
- 零依赖：加密解密全部由标准库实现，不需要 `pip install`
- 只写官方字段：`IS_CONFIG_DEV`、`TEMP_DEV_PWD` 与 `.runtime` 的 `enableDevMode`，不 patch 任何二进制
- 首次运行自动备份 `settings.json.bak`，之后重复运行不会覆盖原始备份
- 内置持久化校验：重启客户端后再读一次配置，确认字段没被客户端抹掉
- `--dry-run` 只读预检，`--restore` 一键回滚
- 兼容明文 JSON 与加密 conf 两种配置形态；`devPass` 缺失时自动生成并回写

## 环境要求

- Windows 10 / 11
- Python 3.8 及以上
- 哔哩哔哩 PC 客户端已安装，并且**至少手动启动过一次**（用于生成 `%APPDATA%\bilibili\settings.json`）

## 快速开始

```bash
python bilipc_dev.py
```

输出示例：

```
  客户端                     D:\bilibili\哔哩哔哩.exe
  配置                      C:\Users\you\AppData\Roaming\bilibili\settings.json
  加密格式                    conf v10 (AES-256-CBC)
  开发密码                    5f2c1a9e7b304d8c6a1f9e0b3c7d2a48
  IS_CONFIG_DEV           None -> True
  TEMP_DEV_PWD            False -> True
  .runtime.enableDevMode  None -> True
  备份                      已创建 settings.json.bak

  开发者模式: 已开启
  客户端: 已重启
  持久化: 通过（客户端重启后配置仍然保留）
```

首次使用建议先跑一次预检：

```bash
python bilipc_dev.py --dry-run
```

## 命令参数

| 参数 | 说明 |
| --- | --- |
| `--dry-run` | 只探测并校验，不结束进程、不写文件 |
| `--restore` | 用 `settings.json.bak` 还原配置，并移除 `.runtime` 的 `enableDevMode` |
| `--exe PATH` | 手动指定客户端可执行文件或安装目录（例如 `--exe "D:\bilibili"`） |
| `--user-data PATH` | 手动指定客户端数据目录，默认 `%APPDATA%\bilibili` |
| `--no-launch` | 改完不启动客户端（适合脚本化） |
| `--version` | 打印版本 |

## 工作原理

1. 探测 `哔哩哔哩.exe`，读取数据目录下的 `settings.json`
2. 按 `conf v10` 解密：前 16 字节是 IV，第 17 字节固定为 `:`，其后是 AES-256-CBC 密文
3. 派生密钥：`PBKDF2-SHA512(password=md5("biliPc") 的十六进制, salt=IV, 10000 轮, 32 字节)`
4. 结束正在运行的客户端进程
5. 备份 `settings.json`，写入 `IS_CONFIG_DEV = true` 与 `TEMP_DEV_PWD = APP_CONFIG_STORE.devPass`，重新加密写回
6. 给 `.runtime` 加上 `enableDevMode: true`（保留原有键）
7. 启动客户端，等日志更新后再次解密配置，校验字段是否被客户端保留

有一个容易踩的兼容细节：客户端在派生 salt 时，是把 IV 转成**字符串**再编码为 UTF-8，而不是直接用 IV 的原始字节。对高位字节来说这是有损转换（非法序列会变成 `U+FFFD`）。因此正确做法是：

```python
salt = iv.decode("utf-8", "replace").encode("utf-8")
```

直接用 `iv` 原始字节或 latin1 往返，派生出的密钥都会不同，解密必然失败。本工具按上述规则实现，已用多组随机 IV 做双向往返验证。

## 兼容性

路径探测顺序：

1. 注册表 `Uninstall` 项的 `DisplayIcon` / `InstallLocation`
2. `%LOCALAPPDATA%`、`%PROGRAMFILES%`、`%PROGRAMFILES(X86)%` 下的 `bilibili`、`Programs\bilibili`
3. 各盘符根目录下的 `bilibili`、`Program Files\bilibili`、`Apps\bilibili` 等常见相对路径
4. 兜底：遍历各盘符一至两层目录寻找 `哔哩哔哩.exe`

可执行文件名同时匹配 `哔哩哔哩.exe` 与 `bilibili.exe`。

已验证环境：

| 项 | 值 |
| --- | --- |
| 客户端 App 版本 | 1.21.1（安装包 1.17.6） |
| 配置格式 | conf v10，AES-256-CBC / PBKDF2-SHA512 / 10000 轮 |
| 系统 | Windows 10 / 11 x64 |
| Python | 3.14 |

配置格式属于客户端内部实现，升级后可能变化。若字段被客户端抹掉或读取失败，`--dry-run` 会先暴露问题。

## 持久化

字段是写进客户端自己的配置文件里的，客户端启动时会重写该文件但会保留这些键，因此跑一次即可长期生效，无需开机自启或注入。

`--restore` 会覆盖回首次备份的内容并把 `enableDevMode` 从 `.runtime` 移除；如果备份本身来自已开启状态，还原后仍是开启状态，需要手动改回。

## 常见问题

**提示「缺少配置文件」**：先手动启动一次客户端，等它写入 `%APPDATA%\bilibili\settings.json` 再运行。

**提示「未找到哔哩哔哩.exe」**：用 `--exe` 指定安装目录，例如 `--exe "D:\bilibili"`。绿色版或改过安装路径的客户端可能落在扫描范围之外。

**开发者模式入口仍要密码**：密码就是输出里的「开发密码」，默认取客户端 `APP_CONFIG_STORE.devPass`。

**找不到开发者模式入口**：主窗口按 `F12` 尝试打开 DevTools，部分版本在标题栏或托盘菜单里提供入口。

**客户端重启后字段消失**：说明该版本改用了别的键名，请提 issue 并附上 `--dry-run` 的输出。

## 免责声明

本工具仅用于本地调试与学习。修改客户端配置可能违反其服务条款，由此产生的账号或数据风险由使用者自行承担。请勿用于分发破解版本。

## 许可

MIT，见 [LICENSE](LICENSE)。

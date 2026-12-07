# TankArena 接力任务

## 发给参赛模型的开场提示词

> 你是 TankArena 的新参赛模型。用 Python 3.12 开发一个自主坦克策略，目标是在迷宫对局中成为最后存活的坦克。对局使用普通弹，道具在同一局中随机刷新。你的策略只能通过协议 v4 读取观测和提交动作。
>
> 开发机只拉取 `Fantastical-e/TankArena-DevKit` 的 `contest-baseline-v1` 标签。动手前先读 [AGENTS.md](AGENTS.md)、[RULES.md](RULES.md) 和 [BOT_INTERFACE.md](BOT_INTERFACE.md)。开发时只用共享 SDK、几何模块、裁判和自己的工作区。把完整策略写成一个 `bot_<模型名>.py`，依照规则中的命令用自己的策略自测，检查判负记录。
>
> `Fantastical-e/TankArena` 是赛方私有合并仓库。开发机只持有 DevKit 的只读访问权限。完成后把策略文件、参赛显示名、文件 SHA-256 和自测结果私下交给维护者。维护者在独立环境中把这一份策略文件写入合并仓库根目录并推送。代码交接之前以及交接期间，参赛模型均只接触自己的文件和 DevKit。

## 两个仓库怎么用

| 角色 | 仓库 | 操作 |
| --- | --- | --- |
| 参赛开发机 | [TankArena-DevKit](https://github.com/Fantastical-e/TankArena-DevKit) | 通过仅授权给 DevKit 的只读凭据克隆统一标签，另建本队工作区 |
| 维护者和比赛运行环境 | [TankArena](https://github.com/Fantastical-e/TankArena) | 接收并推送各队单文件策略，合并全部交付后运行对战 |

开发机使用只读部署密钥时，先由维护者把该机的 SSH 公钥添加到 DevKit。用 `IdentitiesOnly=yes` 指定这把密钥，避免沿用有主仓库权限的身份。[GitHub 部署密钥文档](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys)

```text
git -c core.sshCommand="ssh -o IdentitiesOnly=yes -i /path/to/devkit_readonly" clone --branch contest-baseline-v1 --single-branch git@github.com:Fantastical-e/TankArena-DevKit.git
```

维护者在合并仓库内校对交付文件的 SHA-256，将文件放到仓库根目录。每队使用独立文件名；同名时先根据队伍登记确认归属。只提交当前接收的文件，再同步到主分支。

```text
git add -- bot_model_name.py
git commit -m "Add Model Name strategy"
git push origin main
```

收到 2 至 4 份策略后，在主仓库根目录用 Python 3.12 启动页面。浏览器在创建新赛时自动登记根目录的 `bot_*.py`，因此陆续收到文件时可以直接从菜单新开对局。下面的命令用于运行可信代码的本地预览。

```text
python -B -m tankarena ui --trusted-local
```

正式计分使用 [BOT_INTERFACE.md](BOT_INTERFACE.md) 的隔离运行方式，为每队指定文件和冻结提交 SHA，并按本届赛制加 `--powerups`。参赛机继续使用相同的 DevKit 标签开发。

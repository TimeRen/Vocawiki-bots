# 部署到 Toolforge

前提：已有 Toolforge 成员资格，且能用 SSH 登录 `login.toolforge.org`
（见 [Help:Toolforge/Quickstart](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Quickstart)）。

登录成功只说明密钥配好了，机器人还一步都没跑。下面是把 bot 跑起来的完整流程。

## 1. 建工具账号

在 https://toolsadmin.wikimedia.org/tools/ 点 **Create new tool**，起个名字
（比如 `vocawiki-contrib`，别用大写和点）。建完要**退出 SSH 再重新登录**，
新增的工具组才会生效。

## 2. 进入工具账号并取代码

**先 `become` 再干活**：`toolforge jobs` 要读工具账号里的 kubeconfig
（`/data/project/<工具名>/.kube/config`），而且 job 的工作目录就是工具 home。
在跳板机个人账号下跑，既建不了 job，clone 出来的代码 job 也看不到。

```bash
ssh <你的shell用户名>@login.toolforge.org
become vocawiki-contrib          # 提示符变成 tools.vocawiki-contrib@...
pwd                              # 应该是 /data/project/vocawiki-contrib
git clone https://github.com/TimeRen/Vocawiki-bots.git ~/Vocawiki-bots
cd ~/Vocawiki-bots
ls bots/vocaloid_collection_contributions.py   # 确认 clone 真的成功
```

如果之前在个人 home 里 clone 过，删掉那份，别留着混淆。**注意先 `cd ~` 再删**，
站在目录里删掉它会让 shell 找不到当前目录（`getcwd: cannot access parent directories`）：

```bash
cd ~ && rm -rf ~/Vocawiki-bots           # 在 become 之前、个人账号下执行
```

## 3. 放机器人密码

`user-password.py` 不在仓库里（已 gitignore），要手工建。**Toolforge 上默认所有
文件都是公开可读的**，所以权限必须收紧：

```bash
cat > ~/Vocawiki-bots/user-password.py <<'EOF'
('Renjian-bot', BotPassword('后缀', '机器人密码'))
EOF
chmod 600 ~/Vocawiki-bots/user-password.py
```

后缀是 Special:BotPasswords 里 "Renjian-bot@后缀" 中 `@` 后面的部分，别写成
`Renjian-bot@后缀` 当用户名。

## 自检（下一步之前、或任何时候卡住时）

先让脚本自己检查缺什么：

```bash
cd ~/Vocawiki-bots && ./deploy/toolforge/preflight.sh
```

它会逐项报告仓库、`user-password.py`（含权限）、`pyvenv`、工具账号
kubeconfig 是否就位，并直接打印该补的命令。全绿再往下走。

## 4. 建 venv（必须在 job 容器里做）

跳板机没有编译环境，装不了 wheel，所以用一次性 job 引导：

```bash
toolforge jobs run bootstrap-venv --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/bootstrap_venv.sh"
```

（可执行位已经提交在仓库里，不需要再 `chmod +x`；见排错里那条
「would be overwritten by merge」。）

**注意 command 里的路径是相对工具 home 的**：job 的工作目录是
`/data/project/<tool>`，不是仓库目录，所以必须带 `Vocawiki-bots/` 这一层，
写成 `./deploy/...` 会报 `exitcode 127`。

结束时会打印 `pywikibot <版本> | wikitextparser <版本> on Python 3.x`。容器里的 `$HOME` 就是工具的
`/data/project/<tool>`，所以 `pyvenv` 建在共享存储上，后续 job 直接复用。

> 依赖清单在仓库根的 `requirements.txt`（`pywikibot` + `wikitextparser`）。
> 老的 venv 里只有 pywikibot，**动员令计分要用 `wikitextparser`**，所以升级后要重跑一次
> 上面这条命令（脚本会 `rm -rf pyvenv` 重建，几秒钟的事）。

## 5. 干跑确认链路，再去掉 `--dry-run` 确认登录

**干跑不会登录**：`run_once()` 只在 `write=True` 时才 `ensure_login()`，所以
`--dry-run` 只验证脚本路径、venv、pywikibot 能跑通并读到页面，日志里**不会**
出现 `已登录：Renjian-bot`：

```bash
toolforge jobs run dryrun --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh --dry-run"
cat ~/dryrun.out
```

期望看到 `统计: 依据 listed 重算图表`、`异常报告:`，最后是 `页面无需更新。`；
页面若真有改动，会打印 diff 和 `[dry-run] 加 --write 以保存。`

链路通了之后，**去掉 `--dry-run` 再跑一次**，这一步才会登录：

```bash
toolforge jobs run logincheck --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh"
cat ~/logincheck.out
```

应出现 `已登录：Renjian-bot（权限组：bot, *, user）`。登录失败会直接以非零退出码
报错，并提示检查 `user-config.py` / `user-password.py`。页面本来就无需更新时，
这一跑不会写任何东西。

> **日志位置**：entry 脚本已把 stderr 合并进 stdout（`pywikibot.output()` 写的是
> stderr，不合并则 `工具名.out` 是空的、内容全在 `工具名.err`）。还在用旧版脚本
> 就直接看 `工具名.err`。

## 6. 载入定时任务

```bash
toolforge jobs delete watcher   # 如果之前部署过旧版常驻 watcher
toolforge jobs load ~/Vocawiki-bots/deploy/toolforge/jobs.yaml
```

> 平时不用手敲这两行：`~/Vocawiki-bots/deploy/toolforge/sync.sh` 会拉代码、
> 修权限、校验 `command:` 路径、再 `jobs load`（见「更新代码」一节）。

会创建或更新 `hourly` / `lyrics-plan` / `contributions` / `collection-prune` /
`translations` / `mobilization` 六个任务：

| job | 类型 | 作用 |
| --- | --- | --- |
| `hourly` | schedule（每小时 :17） | 单次完整维护榜单、计数、颜色、报告和统计图；不常驻轮询 |
| `lyrics-plan` | schedule（每天 04:23 UTC） | 比对 AtWiki 歌词页与 voca.wiki 条目，维护「VOCALOID中文歌词wiki补完计划」清单（见第 9 节） |
| `contributions` | schedule（每小时 :53） | 维护贡献页 [[User:人间百态/贡献]]：补新条目、去掉重定向 / 榜单 / 消歧义页，职人模板与歌姬模板只留主模板（见第 10 节） |
| `collection-prune` | schedule（每小时 :07） | 把「已经有条目」的歌从搜集库整行删掉（只查站内事实，不联网问外站，见第 12 节） |
| `translations` | schedule（每周一 03:37 UTC） | 填充 [[User:周某不是轴某/VOCALOID collection搜集库]] 的「翻译来源」（只填空格，每周复检一次，见第 12 节） |
| `mobilization` | schedule（每小时 :27） | 维护 2027 年冬动员令的「计分板」与「排行榜」（见第 13 节；活动 2026-12-01 才开始） |

**五个任务都有 GitHub Actions 兜底**（Toolforge 故障时顶上），详见第 11 节：

| Toolforge | GitHub Actions | 错开的方式 |
| --- | --- | --- |
| `hourly`（每小时 :17） | `update-vocaloid-collection.yml`（每小时 :47） | 差 30 分钟 |
| `contributions`（每小时 :53） | `update-contributions.yml`（每小时 :23） | 差 30 分钟 |
| `lyrics-plan`（每天 04:23） | `update-lyrics-completion.yml`（每天 05:13） | 差 50 分钟 |
| `collection-prune`（每小时 :07） | `update-collection-translations.yml` 的 `prune` job（每小时 :07） | 靠编辑冲突让后到的放弃 |
| `translations`（周一 03:37） | `update-collection-translations.yml` 的 `fill` job（周一 06:43） | 差 3 小时 |

GitHub Actions 跑的也是同一份脚本；两处同时在一轮里相遇时靠编辑冲突（`baserevid`）
让后到的那次放弃，不会互相覆盖。Toolforge 的 `schedule` 任务在两次运行之间显示
`Pending` 是正常的。

需要临时整体跑一轮时，用一次性 job 即可（`run-once.sh` 就是为它留的）：

```bash
toolforge jobs run once --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh"
cat ~/once.out
```

### 部署完的自检（跑一次，别等定时任务）

`sync.sh` 成功只说明**代码和任务定义**上去了，还差一步确认 job 容器里能真正跑起来
（venv、`user-password.py`、出口网络）：

```bash
deploy/toolforge/preflight.sh          # 只读：仓库 / 密码 600 权限 / venv / kubeconfig
toolforge jobs run prune-check --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-collection-prune.sh --dry-run"
tail -n 30 ~/prune-check.out
```

干跑日志里出现 `已登录：Renjian-bot` 和 `待查 N 行` 就说明链路通了（`--dry-run` 不保存
页面）。想验填来源那一档（慢，先只查 3 首）：

```bash
toolforge jobs run translations-check --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-collection-translations.sh --dry-run --limit 3"
tail -n 30 ~/translations-check.out
```

同样的办法可以验另外三个：
`run-once.sh --dry-run`、`run-lyrics-completion.sh --dry-run`、`run-contributions.sh --dry-run`。

## 7. 查看状态与日志

**先 `become <工具名>`**：`toolforge jobs` 只在工具账号下能用，在个人账号下会报
`Failed to load configuration, did you forget to run 'become <mytool>'?`。

```bash
toolforge jobs list
toolforge jobs show hourly
cat ~/hourly.out              # entry 脚本已把 stderr 合并进来
```

要停用定时任务，显式删除即可：

```bash
toolforge jobs delete hourly
```

`jobs.yaml` 里配了 `emails: onfailure`，所以任务失败时会给你发邮件。

### 页面不动、任务看着又在跑

先跑一次体检，把任务状态、最近日志、代码版本、缓存年龄一起打出来：

```bash
cd ~/Vocawiki-bots
./deploy/toolforge/diagnose.sh            # 全部
./deploy/toolforge/diagnose.sh hourly     # 只看某个任务的定义与日志
```

页面「三天没动」有两种完全不同的原因，wiki 上都只表现为页面没变：

* **任务没跑/报错**：`toolforge jobs list` 里状态是 `Failed`，或者根本没这个任务
  （Toolforge 故障后需要 `toolforge jobs load deploy/toolforge/jobs.yaml` 重新载入）。
* **任务在跑但轮不到保存**：一轮维护要挨个问萌百百科，一问几十秒、失败还会重试；
  这类慢查询排在页面保存之前时，整轮会耗在这上面，改动永远等不到写回
  （2026-10-22 起 `hourly` 连续三天没动页面就是这个原因）。现在三处一起兜住：
  保存提到报告之前、缓存每两分钟落一次盘（`flush_caches`）、官方站每轮最多问
  `MOEGIRL_OFFICIAL_BUDGET`（900 秒）且连着失败 3 次就整轮改用镜像站与核对表
  ——问不完只是少填几格，不会再拖到保存不了。

`diagnose.sh` 最后会打印一条 `toolforge jobs run ... --dry-run` 的命令：在 job 容器里
干跑一次，日志里若是「页面无需更新」就是真没东西可改，若是卡住或 traceback 才是故障。

查询「创建者」的规则：条目的创建者是页面**最旧一版**的作者。例外是跨站导入的
页面——voca 从萌娘百科导入时，那一版连作者和时间都抄的是**源站最后一版**的
（用户名写作 `zhmoe>某人`），照它算就会把源站最后一位编辑者当成创建者
（2026-10-10 的反馈）。还有一类导入干脆不写前缀：首版作者就是**搬运者本人**，
来源只留在编辑摘要里（`搬运自萌娘百科…(by. [[zhmoe:User:某人]])`，2026夏 的
`秘书室` 就是 Zhoumou 这样建的），`is_import_note` 认这种摘要。两类条目都改去
源站查源条目自己的最旧一版：`colour`、`counts`、`stats` 都走这条规则
（见 `page_creator`），源站也查不到时宁可不归属，也不拿导入者顶替。
`moe` 报告会把这类首版标成「（萌百导入）」。

哪些曲目计入统计（`is_counted_track`）：REMIX 赛道不算；二创也不算，但判断看曲目
本身——标题写着 `原曲/创作者` 或 `…＃二次创作` 的直接排除，标题看不出来的读页面
正文（自称翻唱/歌ってみた/二创的就是二创，见 `is_derivative`，结果缓存在
`data/vocaloid_collection_derivatives.pickle`）。**「其他部门」这类分组不能按组名
一刀切**：里面既有本季原创曲（Exhibition 这类不排名模块都收在这一组），也有翻唱
（2025夏 的 `魔法(Murata Shiyuu)` 是原创曲、`少女A/Iyowa` 是翻唱）。2026-10-10
之前整组被当成二创排掉，作者们的数字因此少了一块。

图表里已经被写进去的旧数字要靠一次性迁移搬正——图表只会把数字往上抬，
所以「减旧加新」不能每轮都做：

```bash
# 先干跑看 diff（259283 是我的改动落地前的那一版）
toolforge jobs run recredit --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh --dry-run recredit --from-rev=259283"
# 确认无误后去掉 --dry-run 再跑一次
toolforge jobs run recredit --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh recredit --from-rev=259283"
cat ~/recredit.out
```

`--from-rev` 是**迁移基准**：老数字从那一版取，同一基准重复跑结果一致，
CI 与 Toolforge 各跑一次也不会翻倍。迁移完照常跑 `all`，会打印「页面无需更新」。

已经迁移过的账不能再减一遍（旧账在基准版里早就改好了），所以补做后来才发现的那
一类时，加 `--kinds` 只挑那一类：

```bash
# 只处理「首版摘要里写着搬运者、账号却是搬运者本人」的导入（2026-10-10 发现的）
toolforge jobs run recredit --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh recredit --from-rev=259438 --kinds=note"
```

`--kinds=prefix` 是首版用户名带 `zhmoe>` 前缀的那种（第一次迁移处理的就是它），
`--kinds=note` 是摘要里点名源站用户的那种，不给就两类都算。

### 一个人被画成两行（改名 / 马甲）

图表的每一行是「一个人」。两种情况会让同一个人占两行：

* **账号改过名**。MediaWiki 改名**不改写历史修订**，所以旧条目首版上挂的还是旧
  用户名；图例里写的是现用名，于是旧名那一行谁都不认识，单独占一行
  （2026-11-13 `Beikeeeeeeeeeeee` → `贝壳beike`，2026-11-21 报上来的就是它）。
  机器人每轮读站点改名日志（`list=logevents&letype=renameuser`，缓存在
  `data/vocaloid_collection_renames.pickle`，一天问一次），把旧名折回现用名。
* **图例注释里写了马甲**。`:{{color block/wl|#4A4A48}} {{User|贝壳beike}}<!-- 贝壳、Beike、… -->`
  的注释就是「同一个人」的声明，图例认了、图表行也得认。

认出来之后 `render_chart` 把旧名那一行**并到现用名那一行**，数字**取大的那个、不相加**：
两行说的是同一个人的同一批创建，相加会把数字翻倍（2026-11-21 就这么把 `2026冬` 的 23
写成 46，而图表只会往上抬、翻倍的数字永远降不回来）。`removed` / `floors` 账本里记在
旧名下的格子也一起搬到现用名下（同样取大的）。日志会点名：

```
统计: 合并同一人的多行: Beikeeeeeeeeeeee → 贝壳beike、粉丝12323 → 东京成田机场
统计: 账本里 3 格搬到现用名下
```

改了名却还没进图例的人不用管——改名日志已经够用；马甲要并就先写进那条注释。

### 多色格子：只算创建者

一个格子带两种以上颜色（`linear-gradient(...)` 或多段 `bgcolor`）表示**创建者 +
重要贡献者**，不是两个创建者。图表只记其中的创建者，其余颜色只写进报告：

```
统计: 多色格子（只记创建者）: 2025夏/曲名 → 创建者 甲（乙 只记为重要贡献者）
```

创建者按「萌百和 voca 谁先建条目」定（见下一节）；颜色里认不出创建者时按第一个
颜色记并打 warning，**不动其他颜色**（没有证据不能把谁的数减掉）。旧代码把多色格子
记给每个颜色，于是重要贡献者也被算了一份，这类多记的数字随「下调」一并收回。

neta（「其他歌曲」）赛道**照旧按曲目本身判断**（见 `is_counted_track`）：原创曲计入、
二创不计入。2026-11-03 试过「neta 整条不计入」，会把 61 个格子的历史数字一起压下去，
被撤回了；报告里 neta 的多色格子因此仍写 `多色格子（只记创建者）`。

扣的时候**先确认这笔账还在页面上**：`removed`（REMIX/二创）与 `taken_back`
（多色格子的重要贡献者）说的是「这个人总共有多少条该被排除」，不是「这一轮要扣多少」。
`render_chart` 只在「页面数字 − 算出来的数字 ≥ 该格应扣数」时才扣，并把这格
**真减掉的数额**记进 `data/vocaloid_collection_removed.pickle`（`"赛季|用户" -> 已扣数`）。
被这道守卫挡下来的那一次**不记**成「扣过」（记了会让那一格永久停在偏高的数上；
`REMOVED_VERSION` 变了整份账本作废重来）。
所以同一笔账只会扣一次，剩下的人工记账数字不会被一小时啃一块——这就是「检查以前
是否真的记过，别减两遍」的落地方式。

### 人工撤销优先（`data/vocaloid_collection_reverts.pickle`）

页面是**人机共写**的，所以「上一版被整笔撤销」是必须尊重的事实。机器人每轮先读最近
12 版历史（`recent_revisions`），认出「我们的版本被撤销」——人类那版的摘要点名了我们的
revid（`撤销…[[Special:Diff/278253|278253]]`），或 `parentid` 指向我们那一版的
parentid（没写摘要的整笔回退）。认出之后记三件事：

| 记什么 | 作用 |
| --- | --- |
| `rejected`：被撤销那几处改动的**行级**内容 | 之后算出来的改动块与它**完全一致**时就不写（`apply_reverts`） |
| `floors`：人工还原回去的**每个图表格子**的值 | 当作地板，机器人不再把那一格压到它下面 |
| `keep_row_order`：撤销里动到过 `yAxis` 行顺序 | 从此保持页面原有行顺序，不再按创建数重排 |

为什么还要 `floors`：图表每季就是**一整行 JSON**，任何数字一变整行都变，
「块完全相同」对不上；只有按格子比才有意义。2026-11-03 那次
（278253 压低 → 278258 人撤销 → 278259/278266 又压低 7 格）就是只靠行级比对时
反复打架的样子。

日志会点名每次记录：

```
人工撤销记录: rev 278258（人间百态）撤销了 rev 278253 的 2 处改动，75 个数字被还原（记成地板，不再压低）
统计: 尊重人工撤销，跳过 1 处改动（--forget-reverts 可清空这份记录）
```

想让机器人重新算这些改动时：

```bash
# 只清记录、不动页面
toolforge jobs run forget --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh --forget-reverts"
```

`--forget-reverts` 单独给（不点名动作）只清记录；跟 `all` 一起给则清完再跑一轮。
记录 180 天后自动过期，被拒改动块最多留 300 个。

### 创建者按「哪边先建条目」定

贡献列表记的是「萌娘百科及 Vocawiki 上」的创建，所以创建者取**两边先建条目的那一
边**（`first_creator`）：

* 导入版（`zhmoe>` 前缀或摘要里点名搬运）本身就证明萌百在先，直接用萌百创建者；
* 本机自己写的条目也比一遍：本机首版时间 vs 萌百条目首版时间，只有萌百那条**确认为
  同一首 Vocaloid 歌曲**时才算数——要求正文有 `{{VOCALOID_Songbox}}`，且萌百的
  `歌曲名称`、`P主`、`演唱` 与本机曲名对得上（`moegirl_song` / `moegirl_same_song`）。
  对不上就仍记本机作者：`Harmony` 在萌百是另一首歌的重定向，`酒鬼` 在萌百叫`酒豪`
  但那条不是歌曲条目；
* 比对前先**把萌百的重定向跟到底**：镜像站的 API 不认 `redirects=1`，`秒针` 本身是
  `#重定向 [[秒针(Riei)]]`，照原名查只会拿到那行重定向字、把它判成「不是歌曲」。
  歌名同理要拆模板——线上 `真不像话啊` 写作 `{{ruby|真不像话啊|{{lj|みっともないな}}}}`，
  直接比字符串永远比不上（`unwrap_templates`）；
* 结论缓存到 `data/vocaloid_collection_site_order.pickle`（30 天有效，没比出结果的
  7 天后重试）。

比较一条要问萌百 3~4 个请求，全量跑一轮很久，所以单列成一个动作：

```bash
# 先比 50 条（--limit 控制本轮上限），把结论写进缓存
toolforge jobs run siteorder --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh siteorder --limit=50"
cat ~/siteorder.out      # 「本轮比较 50 条，还差 N 条，缓存共 50 条，其中萌百更早 11 条」
```

`stats` / `all` 只用缓存里已有的结论（`allow_compute=False`），没比过的条目暂按本机
首版作者记，等 `siteorder` 补上后再下一轮自动改正。**每小时任务自己也会补缓存**，但
每轮只新比 `SITEORDER_BUDGET`（40）条、最多花 `SITEORDER_SECONDS`（240）秒，已经比过
的直接读缓存、不占预算——否则一条几秒的慢查询会把整轮拖到保存不了（正是 2026-10-22
「三天没动页面」的病根）。这一段**排在保存页面之后**，只填缓存的动作绝不能挡住保存。
萌百镜像连着失败 `MOEGIRL_FAILURE_LIMIT`（5）次就本轮断路，不再一条条撞 30 秒超时。
要看还差多少条，日志里有 `还差 N 条`；想一次跑完就单独跑上面的 `siteorder`（它不限时）。

图表原本只抬不降，只有两处可以往下调（`demoted`，日志里写作 `统计: 下调 …`）：

1. 多色格子里非创建者的那些颜色；
2. 能证明萌百创建者早于 voca 创建者的条目（`side=moegirl` 且本机是自建页）。

加上「neta / REMIX / 二创不再计入」（`removed`）那一类，所有扣减都**只扣到
`computed` 为止**，所以扣过一次之后不会每轮再扣一遍，站外记账的人工数字也不会被啃掉。
其他数字照旧只升不降。行顺序按总数从多到少，**总数相同的行保持页面原有顺序**——
早先按用户名排序时，并列的行每次跑都可能互换，看着像「有人被换掉了」。

### 「任务有没有跑」怎么判断（别只看页面修订）

机器人只在真有 diff 时才保存，所以**页面几天没动也可能是一切正常**（2026-11-03 就
这么误判过一次）。每轮末尾会打一行心跳：

```
本轮结束 2026-11-03T13:52:07Z：页面无需更新
```

看日志要用**工具 home 的绝对路径**，别用 `~`：

```bash
# ✅ 正确：become 之后 HOME 才是工具 home，或者直接写绝对路径
ssh login.toolforge.org \
  'become vocawiki-contrib -- tail -3 /data/project/vocawiki-contrib/hourly.out'

# ❌ 错的：~ 由你自己的登录 shell 展开，指向 /home/<你的账号>，那里没有 hourly.out
ssh login.toolforge.org 'cat ~/hourly.out'
```

`toolforge jobs list` 里 `scheduled` 任务显示 `Pending for <时长>` 是**在等下一轮**，
不是排队卡住：那个时长是「离上一次执行结束」的时间，对照 cron 分钟就能确认它刚跑过
（如 `hourly` 显示 54m → 上一次是 12:17，`lyrics-plan` 显示 8h42m → 04:29）。
`./deploy/toolforge/diagnose.sh hourly` 会把任务状态、`toolforge jobs logs`、心跳行
和缓存年龄一起打出来。

## 8. 萌娘百科交叉比对报告（可选，手动）

贡献列表记的是「萌娘百科及 Vocawiki 上」的创建：页面上标的创建者（格子颜色/图例）
与本机页面的首版作者有时不是同一个人。`moe` 动作会去萌娘百科查同名条目的最旧一版
作者，供人工判断——它**只出报告，不上色、不改数字**，也不在每小时任务里跑：

```bash
toolforge jobs run moereport --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh --dry-run moe"
cat ~/moereport.out
```

报告分三类：`标注与 voca 首版作者不符`、`voca 首版作者是机器人/导入账号`、
`voca 还没有页面（红链）`，末尾列出「若照萌娘结果归属，各创建者会得到多少」。
红链里在萌娘也没有同名条目的只报数量，不逐条列出。
结果缓存在 `data/vocaloid_collection_moegirl.pickle`（7 天有效期），同一条重复跑
不会再把萌娘 API 敲一遍。萌娘是别人的 wiki，别把它加进 `hourly` 或
`run-once.sh` 的默认 `all`。

查的是**镜像站** `moegirl.icu`：官方 `zh.moegirl.org.cn` 要登录才给用
`prop=revisions`/`list=search`（匿名直接回 `action-notallowed / Unauthorized API
call`，连 pywikibot 探测模块参数的 `action=paraminfo` 都挡），而且官方站慢得多，
这份报告要问上千条，所以只问镜像。镜像的 pageid 与官方一致、历史也完整
（`moegirl.uk` 就不行，它的历史是后来导入的，最旧一版是镜像自己的搬运账号）。

**镜像有个盲点**：它抓的是匿名可见的版本，萌百「待审核」的条目在它那儿根本不存在，
于是被当成「没有同名条目」。所以每小时任务解析导入条目的真创建者时，镜像找不到
会再去**官方站**确认一次：先按 voca 的标题（含标点变体）找，对不上时用导入版记的
「源站那一版作者 + 时间戳」反查源条目名（voca 常把条目改成自己的消歧写法——
`Flare(PedestrianP)` 在萌百叫 `Flare(初音未来)`；时间戳要完全一致才认）。

官方站要机器人密码。密码文件在工具账号的 `~/Vocawiki-bots/user-password.py`
（仓库里没有，`.gitignore` 挡着），加一条：

```python
('zh', 'zh', '你的账号', BotPassword('后缀', '机器人密码'))
```

`user-config.py`（会提交到仓库）**不填** `usernames['zh']`——账号不进公开仓库，
`bots/vocaloid_collection_contributions.py` 直接从上面这个文件读。GitHub Actions
那边要把这一条也加进 secret `USER_PASSWORD_PY`。

**但云 IP 登录不上**：2026-10-10 实测，从 Toolforge（Wikimedia 云 IP）发
`action=login` 会被回 `Incorrect username or password entered. Please try again.`
——同一组凭据在本机（住宅网络）是能登进去的（日志会打出对面这句话，看到它就说明
不是密码写错）。所以云上的跑法基本取不到官方站，代码里因此留了一张核对表
`MOEGIRL_FALLBACK`：只在这 25 条「镜像没有、官方站又问不到」的条目上用**查实过
的**结论兜底（表里有它们对应的萌百源条目名与创建者），在线结果永远优先。等哪天云
上也能登录，把那张表删掉即可。表少一条，那一条在云上就会被算成「无归属」，重算图
表时那个数字（连同该减掉的二创）往下走，而本机能登官方站的一轮又把它抬回去，于是
同一位用户的同一格在 1/2 之间反复——改表时务必对照 `moe` 报告里「官方站才查得到」
的那批条目补齐。

官方站的结论缓存在同一个 `data/vocaloid_collection_moegirl.pickle` 里，多存一位
来源（`icu` / `zh` / `table`）：官方站说「没有」才算定论，7 天内不再问。它握手
超时很常见（实测重试一两次就能过），所以每条最多试 `MOEGIRL_OFFICIAL_ATTEMPTS`
次，登录失败也只影响这一轮——问不到就保持「未知」，不会把「没问到」写成「没有」。

每小时任务也会查镜像：跨站导入的条目要靠它找真正的创建者（见上一节），查到的
结果同样缓存在 `data/vocaloid_collection_moegirl.pickle`。镜像不是自己的 wiki，
请保持 `MOEGIRL_DELAY` 这层限速，别把间隔调没。

## 9. VOCALOID中文歌词wiki 补完计划（每天）

`bots/vocaloid_lyrics_completion.py` 维护
[[User:人间百态/VOCALOID中文歌词wiki补完计划]]：Vocaloid 中文歌词wiki
（`w.atwiki.jp/vocaloidchly`）里**还没有** voca.wiki 条目的歌曲页面清单。
`jobs.yaml` 里的 `lyrics-plan` 每天 04:23（UTC）跑一次，也可以手动跑：

```bash
toolforge jobs run lyrics --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-lyrics-completion.sh --dry-run"
cat ~/lyrics.out
```

比对的三条规则：

* **来源**：AtWiki 的「全ページ一覧」（`/list?sort=pagename`，100 条一页，约 86 页）。
  按页面名排序而不是按更新时间，否则抓取过程中更新的页面会漏页 / 重页。
* **对应**：voca.wiki 上所有带 `{{VOCALOID Songbox}}` 的条目，比对名有三种——条目
  标题、条目的全部重定向、Songbox 的 `|歌曲名称=`（`{{lj|…}}` 里的日文名与中文名）。
  AtWiki 页面名是日文、voca 条目标题多是简中，只比标题会把「千本桜」
  （条目标题 `千本樱`）、「卑怯戦隊うろたんだー！」（条目标题 `卑怯战队UROTANDA`）
  当成还没建，其实两者都是条目的重定向。歌名结尾的 `！` / `?` 各站写法不一
  （AtWiki 写「卑怯戦隊うろたんだー！」，条目的重定向只写「卑怯戦隊うろたんだー」），
  所以精确比对落空后还会再去掉**结尾**标点比一次；名字中间的标点不动，
  否则「14」与「1/4」会被并成一条。
* **消歧义页**：正文去掉链接后几乎没有文字（`pages/667`「Alice in Dreamland」
  就只有两个链接），或页面上写着「消歧義頁」的，都不是歌曲，不进清单。
  导航 / 目录 / 站务 / 测试页同理（`歌名な行`、`初音ミク` 这种索引页也靠这条排掉）。
* **站务页（按 pid 排）**：`pages/2`「メニュー」、`pages/1557`「LOG下半年」、
  `pages/829`「求翻譯認領頁」这些是导航 / 目录 / 日志 / 留言页，正文以链接或留言为主，
  永远不会有对应条目。`NON_SONG_PIDS` 里列了确认过的 pid（改名也不影响）；
  另外正文区里链接 ≥ 12 个而正文不足 120 字的，按「只剩链接的目录页」排掉。
  反过来不能按关键词猜：`pages/3518`「合唱コンクール」、`pages/3609`「未完成人間」
  都是真歌，所以只排确认过的页面。
* **目录页（按正文表头）**：`pages/11`「初音ミク原創曲」这一族（11/12/13/14/16/17/48/49/
  55/56）正文开头是 `格式(暫定)這裡是曲名網址:原創曲…`，后面是「曲名 / 作者 / 網址」表格，
  一首歌都不是。判据就是这段表头（`CATALOG_MARKERS`），不是标题关键词；
  `pages/125` 那种「中文歌詞列表…」页码目录按标题前缀排掉。
* **没填内容的模板页**：`pages/1427` 这类页面正文就是没填的模板
  （`作詞：作曲：編曲：歌：翻譯：(想具名的話寫在這裡…)`），没有翻译、补不了，
  也不进清单。判据是「`翻譯：` 后面紧跟 `(想具名`」（`UNTRANSLATED_MARKERS`）——
  只认这一种写法，像 `pages/2127`「月雪花」那种「有翻译、文末残留模板提示」的页面不会误删。
* **聊天记录 / 留言页**：`pages/60`「Shoutbox擬人頁」正文是 K 岛的闲聊记录
  （`(´ﾟДﾟ\`)`、`星期一期末考`），里面有 **84 个** `2008-06-15 03:45:21` 这种时间戳，
  却一个歌曲标记都没有。判据：时间戳 ≥ 3 个（`CHATLOG_MIN_STAMPS`）**且** `作詞` / `作曲` /
  `詞：` / `曲：` / `歌：` / `翻譯` / `譯：` / `译：` 全都没有（`SONG_MARKERS`）。
  两个条件缺一不可——歌词里写日期是常事，而 `pages/8344 ナタリー` 那种只用
  `曲：` / `歌：` / `译：` 的真歌页也不能被当成聊天记录。
* **「歌曲以外的翻譯」列出的页面**：`pages/448` 是广播剧 / 小剧场 / 散文 / 视频解说的
  翻译索引，它列出的 19 个页面同样不是歌曲。机器人每轮（跟 AtWiki 清单一起缓存）
  抓一次它的正文区链接并排除；以后新增的同类页面自动跟着排除，抓不到就只警告、不排除。
* **`曲名/作者`、`曲名(作者)`、`作者 - 曲名`、`曲名 > 作者`**：AtWiki 的页面名常写成
  `ECHO/Crusher-P`、`セカイ(DECO*27×堀江晶太(kemu))`、`シンデレラ/DECO*27`、
  `DECO-27×堀江晶太(kemu) - セカイ`、`EAT ME > OSTER project`，而 voca 的条目名是
  `ECHO(Crusher-P)`、`世界(初音未来)`、`灰姑娘(DECO*27)`、`EAT ME`。
  整串名字比不上时就把「作者」拆出来当佐证：曲名要出现在条目的 Songbox 歌名里，
  **并且**拆出来的作者要出现在条目的 `|P主=` 里才算匹配。作者佐证是必须的——
  「1/4」拆开就成了「1」，没有佐证会误配；`シンデレラ` 同时是 `灰姑娘(DECO*27)` 与
  `灰姑娘(zig)` 的歌名，也是靠 `P主` 消歧；作者对不上时宁可不匹配（留在清单里）。
  分隔符只认**两侧带空格**的 `-` `－` `—` `>` `＞`：`DECO-27` 里的连字符、
  `かがみのむこう＞`、歌名里的 `←→` / `→` 都不切。`DECO-27` 与 `DECO*27` 的标点差异
  在比作者时会被忽略（去标点后再比）。
* **作者名的两种写法**：`pages/7621`「Call/LamazeP」对应条目 `Call`，而条目的
  `|P主=` 写的是 `ラマーズP`——字面毫不相干，但 voca 上 **`ラマーズP` 就是重定向到
  `LamazeP` 的**。所以作者佐证的第三步会把两边都解析成站内条目标题再比
  （`LamazeP`→`LamazeP`、`ラマーズP`→`LamazeP`，相等即同一个人）；
  `きくお`/`Kikuo`、`梨本P`/`梨本うい`、`ぐいあの`/`Guiano` 同理。
  只有两边解析到**同一个页面**才算，比字面比更严。
* **`【GUMI】曲名【オリジナル】` 这类标签**：页面名首尾的 `【…】` / `［…］`
  是歌姬名 / 投稿分类 / 版本说明，逐层剥掉再比（`【GUMI】ケッペキショウ（洁癖症）`
  剥成 `ケッペキショウ（洁癖症）`，括号里正好是条目 `洁癖症` 的标题 → 命中）。
  页面名结尾多挂的「中文歌詞」后缀（`Re:birthed中文歌詞`）也会去掉再比。
* **繁简写法**：AtWiki 写 `魔法少女幸福論`、voca 条目叫 `魔法少女幸福论`。机器人用 voca
  自己的 `action=query&prop=info&converttitles=1&variant=zh-hans` 把页面名转成简体再比
  （口径跟站内搜索一致，不自己造字表），结果缓存在 `..._variants.pickle`，
  只对新出现的名字发请求（首批约 100 个请求）。

缓存都在 `data/` 下：`..._pages.pickle`（AtWiki 清单 + 非歌曲页清单）、
`..._index.pickle`（voca 歌名索引 + 歌名→作者的候选表）、`..._verdicts.pickle`
（逐页判定）、`..._variants.pickle`（页面名的简体写法）。**AtWiki 清单 12 小时**有效、
**歌名索引只 1 小时**（`--index-max-age`）：索引旧了会先用 `list=recentchanges` 把
「建索引之后新建 / 移动过的条目」补进去（超过 500 个就直接重建），所以今天新建的条目
当天就认得出——不这么做的话，索引每滞后一天，就会把已经有条目的页面重新加回清单
（277313 那次把 `AGE`、`Sr.Wonderland` 加回来就是这么来的）。判定 30 天后重核。

**改了判定规则就把 `VERDICT_VERSION` 加一**：逐页判定缓存里存着版本号，旧版本的判定
会被当成过期、重抓一遍。不然新规则（目录页 / 空模板 / 聊天记录这类正文判据）要等
30 天 TTL 到期才生效，中间一个月里页面照样错。当前是 **3**；加一之后那一轮要重抓
几千个页面（本地约 25 分钟、Actions 上约 4 分钟），属正常。

另外还有一道保险：页面表头注释里写着「已匹配 N 個」，**本轮算出的 N 比它小就不保存**，
只打 `ERROR`（`--allow-shrink` 可以强行保存）。那是缓存不全的信号，宁可这一轮不写。
**第一次跑**要把还没对应的几千个 AtWiki 页面逐个抓一遍，慢几分钟；
之后每轮只补新页面。抓不到的页面不会写进判定缓存，下一轮接着试（宁可多留一条，
也不会因为一次网络失败把页面从清单里删掉）。

新规则（分隔符 / 标签 / 后缀 / 繁简）认出来的页面**每次都会重抓一次正文**：这些页面
以前一直在清单里，判定缓存说「是歌」，但可能是空模板。不验的话会把它算进「已匹配」，
统计就虚高了。代价是每轮多抓几十个页面。

## 10. 贡献页（每小时）

`bots/user_contributions_navbox.py` 维护 [[User:人间百态/贡献]]（[[User:人间百态]]
上那个导航框）。`jobs.yaml` 里的 `contributions` 每小时 :53（UTC）跑一次：

```bash
toolforge jobs run contributions-check --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-contributions.sh --dry-run"
cat ~/contributions-check.out     # 一次性 job 的日志按 job 名另存
```

`contributions` 这个名字被定时任务占着，一次性 job 要另起一个（如 `contributions-check`），
否则 `toolforge jobs run` 会报 `A job with the name contributions already exists`。

规则：

* **Vocawiki时期**：用 `list=usercontribs&ucshow=new` 取这个账号建过的页面，注释以
  「由 Vocawiki条目辅助工具 创建」开头（不含「同名条目消歧义」）的就是歌曲条目，
  已经在清单里的按标题跳过，新的接在末尾、每组 10 条重新编号。
  标题末尾带括号消歧后缀的（`希望(Dopamine)`、`Redial(鹤三)`）写成
  `希望(Dopamine){{!}}希望` 这样**只显示括号前的歌名**，与页面上原有的写法一致。
  清单里已有的条目也复核一遍：**重定向**改写成它的目标页（目标已在清单里就直接去掉；
  目标查不到时保留原条目，不凭空删），**消歧义页**直接去掉。
  判定消歧义页只认 `Category:消歧义页` 或 `{{消歧义页}}` / `{{Disambig}}` 本身 ——
  带「消歧」二字的**维护**分类（`消歧义模板链入页面错误` / `消歧义模板链入页面不存在`，
  正文用 `{{About}}` 指向消歧义页时自动加）不算，那是「条目用错了模板」，
  页面仍是正常条目（2026-10-21 `涅槃(HotaRu)` 就是被旧规则误删的）。
  **榜单页**（`周刊UTAU排行榜67`、`月刊VOCALOID排行榜250` 这类）也是用这个工具建的，
  但它们列在 `Category:榜单` 的分类树里（层级太深查不到时退回标题正则 `…排行榜N`），
  同样不进歌曲组——周榜的汇总链接在下面的 VOCARAN 组里已经有了。
  只剩 1 条的末组标签写 `411`，不要写成 `411-411`（2026-12-07 修）。
* **歌姬模板**：只取 `…创建：歌姬模板` 的**主模板**——`Template:IA/2026`、`Template:歌爱雪/2011`
  这类按年份拆开的子页面归到 `Template:IA`、`Template:歌爱雪`，子模板本身不列。
* **vocaloid职人模板**：只取 `…创建：P主模板` 的主模板，整组按每组 10 个重新编号；
  `Template:Ichi`、`Template:Amala` 这类手工建的、没有工具注释的不动。
* 补回来的旧条目按**创建时间**插回原位（清单是按创建顺序编号的），不会排到最末尾。
* 萌百时期、列表等其余分组原样不动；内容没变就不保存。

## 11. GitHub Actions 兜底（Toolforge 故障时）

每个机器人各有一份 GitHub Actions 工作流，跑的是同一份脚本，只是时间错开：

| 工作流 | 对应 Toolforge 任务 | 运行时间 |
| --- | --- | --- |
| `.github/workflows/update-vocaloid-collection.yml` | `hourly` | 每小时 :47（Toolforge :17） |
| `.github/workflows/update-contributions.yml` | `contributions` | 每小时 :23（Toolforge :53） |
| `.github/workflows/update-lyrics-completion.yml` | `lyrics-plan` | 每天 05:13（Toolforge 04:23） |
| `.github/workflows/update-collection-translations.yml`（`fill` job） | `translations` | 每周一 06:43（Toolforge 周一 03:37） |
| `.github/workflows/update-collection-translations.yml`（`prune` job） | `collection-prune` | 每小时 :07（与 Toolforge 同时，靠编辑冲突让后到的放弃） |

**唯一的前置条件**是本仓库 Settings > Secrets and variables > Actions 里的
`USER_PASSWORD_PY`（四个工作流共用，写法见工作流文件顶部的注释）；`VOCA_USERNAME`
可选。

Toolforge 挂掉时不用做任何事，他们照常按上表运行。想立刻手动跑一轮：Actions 页面
选中工作流点 **Run workflow**，或用外部心跳（`repository_dispatch`，事件名分别是
`update-vocaloid-collection` / `update-contributions` / `update-lyrics-completion` /
`update-collection-translations`）。

两点差别要知道：

* `update-lyrics-completion.yml` 用 `actions/cache` 保存 `data/`（AtWiki 页面清单、
  voca 歌名索引、逐页判定），并以 `--max-age 90000`（25 小时）复用 **AtWiki 页面清单**。
  歌名索引不再跟着这个 25 小时走：它有自己的 1 小时 TTL（`--index-max-age`），
  缓存旧了会先用 `list=recentchanges` 增量补齐。这一点很要紧——以前索引跟着 25 小时
  复用，而 Actions 的实际间隔正好 ~24 小时，于是每一轮都在用昨天的索引，把前一天
  刚建的条目当成「还没有条目」（277313 把 `AGE`、`Sr.Wonderland` 加回来就是这个原因）。
  实测（2026-10-21，冷缓存、GitHub runner）：清单 23 秒、歌名索引 2.5 分钟、逐页判定
  3.4 分钟，一轮约 6.5 分钟；工作流给了 60 分钟超时作余量。Toolforge 上同一轮要慢得多
  （它的出口到 AtWiki 约 2～3 秒/页）。
  `update-collection-translations.yml` 同理，缓存的是逐首查询结果（见第 12 节）；
  丢了缓存只会慢，不会写错（查不到来源的格子保持空白）。
* GitHub Actions runner 是公网 IP，AtWiki 可能给它 Cloudflare 挑战。挑战页会被判成
  「读不到正文」，机器人对读不到的页面一律**保留**（不删清单条目），清单页本身也
  不会因为抓不到来源而被刷空（`collect_pages` 会直接放弃本轮）——只会少更新，不会写坏。

Toolforge 恢复后如果想停掉某一路，删掉对应工作流里的 `schedule` 触发器（保留
`workflow_dispatch`）即可；反之同理。

## 12. VOCALOID collection 搜集库的「翻译来源」（每周）+ 删行（每小时）

> **状态（2026-10-28）**：拆成两条任务——填来源**每周一次**（Toolforge 周一 03:37、
> GitHub Actions 周一 06:43），删「已经有条目的行」**每小时一次**
> （`collection-prune`，只查站内事实，不联网问外站）。
> 2026-10-22 曾短暂停过：自动写的前几版都查错了 P主（同名不同曲），页面主人把那些
> 编辑整笔回退了（274554 / 274591 / 274593）；修好「每个来源都核对 P主」「只认自己
> 写过的格子」之后重新开起来。

`bots/vocaloid_collection_translations.py` 填
[[User:周某不是轴某/VOCALOID collection搜集库]] 表格里的「翻译来源」一栏，
并顺带维护它（每次都是重新读页面、按当前内容算 diff 再保存）。

**只填空白格**：别人已经写过的格子一个字都不动，所以可以和页面主人手工编辑共存。
每首歌按可靠程度依次查四个来源，最多记 3 条：

| 来源 | 判定方式 | 说明 |
| --- | --- | --- |
| ~~VOCALOID中文歌词wiki~~ | **暂停**（`USE_ATWIKI = False`）：2026-10-22 页面主人看到 4 笔同名不同曲后要求「暂时不收录中文歌词wiki」 | 恢复时还要过「投稿年 = 赛季年」那一关，见下 |
| 网易云音乐 | 歌名（含 `alias` / `transNames`）对上**且** P主 出现在歌手 / 专辑名里，`tlyric` 非空**且和原文对照得上**（译文行落在原文的时间点上） | 只有歌名对上一定不够（见下）；没有对照的 `tlyric` 不算（见下）；歌名搜不到时再搜「P主 歌名」 |
| B站 | 条目里的 `{{BilibiliVideo}}` 优先，否则关键词搜索；搜来的视频要标题 / 简介里**同时**有歌名和 P主 | 读视频简介、评论区、弹幕里的「`翻译：某人`」+ 中文歌词；弹幕只在别的来源都空着时才读 |
| 巴哈姆特 | `bahamut_search`（见下）+ 顺着 B站简介里的外链进入；搜到的页面要标题对得上、正文有译文署名 | 站内搜索是前端渲染的空壳（0 个链接），改用 `site:home.gamer.com.tw` 搜索引擎拿作品页（实测 10 个链接），站内矩阵与「照 JS 找接口」作后备 |

几点实现细节：

* **网易云只搜歌名会漏**：同名曲热门时正确的那首排到十几位之后——`hubble`（歩く人）、
  `walker`（Mizore）、`次世代`（Sohbana）、`liar`（ざし）都是这样漏掉的。现在歌名
  搜不到就再搜「P主 歌名」，前几条基本就是他本人的投稿（2026-10-25 一轮因此新填 7 行）。
  同一首歌的 remix / cover 仍然不认：`Silver Lining` 不能对上
  `Silver Lining (Yandere VIP Remix)`。
* **网易云的译文要和原文对照得上**（2026-10-28）：接口里 `tlyric` 非空还不够，
  译文行必须落在原文的时间点上（`translation_matches_original`，至少一半对得上）。
  网易云给没有译者投稿的歌也会配一条 `tlyric`，但那和原文各唱各的——
  `Self Decision`（id 1945588853）46 行没有一行对得上，站点上就是没有翻译；
  `walker` / `liar` 虽然没人署名，52 行却一一合上，确实有译文（时间轴有
  `[mm:ss.xx]` 与 `[mm:ss:cc]` 两种写法，两种都认）。署名只用来写 `(by. 译者)`。
* **每个来源都要核对 P主**，只对歌名远远不够：
  * AtWiki：`Linaria` 那一页（p/7861）是 Mysteka 的、`EDEN`（p/6060）是 真尋P 的、
    `Reboot`（p/4993）是 ジミーサムP 的、`Redial`（p/5279）是 kz 的 —— 四条全错；
  * 网易云：`月之花` 被安上了 Daoko 的 `月の花`、`言灵` 被安上了 V.W.P 的 `言霊`
    （38 条里错 25 条）；
  * B站：`RITA` 记上了 TED 演讲的翻译视频、`亡灵` 记上了有声书、`潘多拉` 记上了
    玩法视频、`狂信者` 记上了黑执事 OP。
  ASCII 的 P主 按词边界比（`Hal` 不会匹配 `halcyon`）；P主 一栏空着就只查 B站弹幕
  之外的可靠来源。
* 署名（`credit_name`）只认**带冒号**的 `翻譯：` / `译者：` / `中文歌詞：` / `嵌字：`，
  并且长度 ≤ 20 字。首版不要求冒号，于是「词句是用**谷歌翻译成英文后根据英文翻译而来**」
  这种句子被当成了译者名（真实案例：`ensemble`）。
* 歌名归一化（`title_key`）会去掉 `{{lj|}}`、链接、注释、末尾的 `(消歧义后缀)`，
  但**不做**模糊匹配——同名不同曲宁可不记，也不能写错来源。
* 只改两种格子：空的，和自己写过的（内容与缓存里记过的 `sources` / `written` 逐字
  相同）。别人写过的格子一个字都不动，**哪怕格式和机器人一模一样**——页面主人也按
  `[链接 说明(by. 译者)]` 写，早先按「格式像机器人写的」认领，把他的
  `巴哈姆特(by. 月勳)`、`B站笔记(by. YUSI雨似)` 覆盖甚至清空了（2026-10-22）。
  缓存丢了就宁可少更新（宁可不认，也不越权）。
* 判定规则一改，把 `CACHE_VERSION` 加一，旧缓存自动作废重查。
* **复检每周一次**（`--ttl` / `--miss-ttl`，默认都是 7 天）：查到的、没查到的都一样，
  2026-10-28 页面主人定的口径。定时那一档固定带 `--refresh`，保证每周真重查一遍
  （定时器早跑晚跑几十秒也不会漏掉某一周）。
* 逐首缓存（`data/vocaloid_collection_translations.pickle`）与 AtWiki 页面清单缓存
  （`…_atwiki.pickle`，7 天）。第一轮最慢（一百多首歌要逐首抓），之后每周把该重查的
  歌轮一遍。
* **每一届各有一份 `--limit` 预算**：`--limit 80` 是「每届最多 80 首」，十几届互不
  挤占。以前是一份全局预算按页面顺序截断，头几节每轮都用光，最后一节（`2022秋`）
  一行都轮不到——2026-10-28 的反馈就是这个。日志里每届都会打一行
  `ボカコレ2022秋：本轮查了 N 首（共 M 行）`。
* 查不到的格子保持空白（中文原创曲本来就没有「翻译来源」可填），实测命中率约
  1/6——**宁可空着也不写错**。
* **按核对时间轮转**（`query_order`）：同一届内从没查过的排最前，其次是最久没查的。
* 每轮结束打一张进度表（`season_coverage`），一眼看出哪一节被落下：

  ```
  待查 159 行、本轮查了 60 首、改动 3 行
    ボカコレ2020冬 16 行：页面已填 2、核对过 16、没核对过 0
    ボカコレ2022秋 30 行：页面已填 0、核对过 0、没核对过 30
  ```

  某一节「有行却认不出任何曲名」（表格被改过）会打 `WARNING`，不会再静悄悄什么都不做。
* 只跑某几届：`--season 2022秋`，可以写多个（`--season 2022秋 --season 2023春`
  或 `--season 2022秋,2023春`）。这一轮只查、只写这几届，删行与补录也一并跳过
  （别的赛季一个字都不动），用来单独收尾或验证某一届到底卡在哪。
  标题写法不统一也认得：`== ボカコレ2022秋 ==`、`=== ボカコレ2022秋 ===`、
  `== [[…|ボカコレ2022秋]] ==` 都归到 `ボカコレ2022秋`（2026-10-28：以前只认第一种，
  认不出的整节被算进上一节，于是 `--season 2022秋` 匹配 0 行、`2021秋` 有 91 行）。
  `--season` 匹配不到任何一届时直接报错并列出页面里认到的赛季，不再静默 0 行。
* 排查「这一届为什么查不到」：

  ```bash
  python bots/vocaloid_collection_translations.py --list-seasons
  ```

  逐条打印页面里的赛季标题（行号、层级、原文 → 规范名、行数、已填来源数），
  并标出「标题里有年份季节却没被认成赛季」与「像子页面引用的行」这两种隐形原因。
* 只跑某个来源：`--only-source bahamut`（也可 `netease` / `bilibili` / `atwiki`，
  可叠加）。新结论会和缓存里已有的来源**合并**，不会把别处查到的更全的结果冲掉。
  巴哈姆特这条刚打通时，用它一轮就能把「只差巴哈姆特译文」的格子补上，不用重查
  网易云与 B站：

  ```bash
  python bots/vocaloid_collection_translations.py --only-source bahamut            # 干跑
  python bots/vocaloid_collection_translations.py --only-source bahamut --write     # 写页面
  ```

### 巴哈姆特：作品页是怎么找到的

搜索结果页是前端渲染的，**静态地址全是空壳**（2026-10-28 用
`--probe-bahamut 千本桜` 逐个试出来的）：

| 地址 | 结果 |
| --- | --- |
| `html.duckduckgo.com` + `site:home.gamer.com.tw` | **200、31 534 字节、10 个作品链接** ✓ |
| `search.gamer.com.tw/?q=…`（`q` / `keyword` / `kw` × 带不带 `t=3`） | SSL EOF（TLS 握手被掐） |
| `home.gamer.com.tw/search.php?…` | 200，但 58–77 KB 全是 JS 空壳、0 个链接 |
| `home.gamer.com.tw/creationSearch.php?…` | 200、1 968 字节、0 个链接 |
| `www.bing.com/search` | 200、122 238 字节、0 个链接 |

所以 `bahamut_search_chain()` 的顺序是：**搜索引擎 → 站内矩阵 → 照 JS 找接口**。

1. **搜索引擎**（`WEB_SEARCH_URLS`）：DuckDuckGo HTML 优先、Bing 次之，查询写成
   `site:home.gamer.com.tw 歌名`。拿到的是 `home.gamer.com.tw/artwork.php?sn=…`，
   正是要的作品页。DDG 的结果链接是 `//duckduckgo.com/l/?uddg=…` 这种转义形式，
   `bahamut_artwork_urls()` 会先整体反转义再扫，所以照样认得出。
2. **站内矩阵**（`bahamut_search_templates`）：`BAHAMUT_SEARCH_BASES`（4 个基址）×
   `BAHAMUT_SEARCH_PARAMS`（`q` / `keyword` / `kw`）共 12 个组合。现在一个都不通，
   但留着当后备——哪天对方改成服务端渲染就自动接上。
3. **照 JS 找接口**（`bahamut_api_templates`）：站内那一页回的是空壳时，读它引用的
   前 4 个 bundle、把像接口的路径挑出来拼成 `…?参数={kw}` 再试（应对对方换 XHR 接口）。

命中的地址写进 `data/bahamut_search.pickle`（30 天），之后只先试它；三层都失败时
整轮只报一次 `WARNING` 并停手（不会为每首歌白试二十来个地址）。旧写法
`creationDetail.php?sn=…` 也认。

查具体情况：

```bash
python bots/vocaloid_collection_translations.py --probe-bahamut 千本桜
```

每个地址打印 `HTTP 状态 / 字节数 / 作品链接数`，最后给出结论（`结论：用 …`）；全都不行
时还会把搜索页引用的 JS 与其中出现的接口地址列出来——照着把能返回结果的地址加进
`BAHAMUT_SEARCH_BASES` 即可。

### 删掉「已经有条目」的行（每小时，`--prune-only`）

页面主人手工做的是：某首歌条目建好之后，把搜集库里对应那一行删掉（rev 274610 删了
`Maison` / `Tokyo Nighthawk` / `Equivalent`）。机器人也做这一步——它只看**站内事实**，
不联网问外站，所以单独一条每小时的 `collection-prune` 任务：

```bash
./deploy/toolforge/run-collection-prune.sh --dry-run   # 只打印会删哪些
./deploy/toolforge/run-collection-prune.sh             # 真删（Toolforge 上每小时 :07）
python bots/vocaloid_collection_translations.py --write --prune-only
```

填来源的 `translations` 任务（每周）里也会先删一遍再填，省得给马上要删的行白查
（`--limit` 不浪费）；`--no-prune` 可以关掉。

证据两条，都是站内事实：

| 证据 | 说明 |
| --- | --- |
| 贡献列表标了「已创建」 | `{{colorlink|#色|曲名|名次}}`（已创建）而不是 `[[曲名|名次]]`（未创建） |
| 条目存在 **且** P主 一致 | 跟重定向、排除消歧义页，再读条目的 `|P主 =` 与这一行比 |

标题用 `strict_key()` 比：归一化方式与 `title_key()` 相同，但**保留** `(消歧义后缀)`。
这一条是踩过坑才加的——`[[EDEN(酔シグレ)|EDEN]]` 剥掉括号会撞上 みつばちぼっち 的
`EDEN`，`[[言灵(PiroP)|言灵]]` 会撞上 kamome sano 的 `言灵`，两条都会被误删
（2026-10-25 实测）。条目里没写 P主 时一律不认，宁可漏删。

一行两侧都有歌、只有一侧有条目时只清那一侧；两侧都有条目才整行删（连它前面的
`|-` 一起删）。

**只清一侧会留下半行空白**（表格中间凭空多出一条空白带，2026-10-25 反馈），所以清完
之后还有两步收尾（都在 `run_once` 末尾、保存之前）：

1. `compact_sides()`：把同一侧后面的曲目依次上移补位，空位移到表尾——顺序不变、
   曲目一个不丢。整行连另一侧一起删会连带丢掉那首还没条目的歌（rev 274610 手工删
   行时 `没有心` / `ORDER` 就是这么没的）。
2. `remove_blank_rows()`：两侧全空的行连 `|-` 一起删掉（表格真的少一行）。

编辑摘要会写清这轮做了什么（`补 N 行、删掉 N 个已有条目的行、曲目上移补位 N 行、
删掉 N 个空行`）。

```bash
python bots/vocaloid_collection_translations.py --prune-only      # 干跑：只打印会删哪些
python bots/vocaloid_collection_translations.py --prune-only --write   # 真删（每小时这一档）
python bots/vocaloid_collection_translations.py --write           # 删 + 填来源（每周这一档）
python bots/vocaloid_collection_translations.py --write --no-prune  # 只填来源，不删行
```

### 补录「外站有翻译、搜集库没录入」的曲目（`--add-missing`）

**为什么需要它**：页面里有几届的表**只有表头、一行数据都没有**（2026-10-28 的
`ボカコレ2022秋`、`2023春`、`2023夏`、`2024冬`、`2025夏`、`2026冬`、`2026夏`）。
机器人只在「已存在的行」里填来源，所以那些届永远没有可填的格子——必须先补行。
`--season` 现在按**标题**判断这一届在不在（不是按「有没有歌」），空表会打一行
`表格是空的（只有表头），要补行请加 --add-missing`，不会再把 2022秋 当成不存在。

补行靠活动清单反查（`missing_songs`）：某一届第 N 名是哪首歌、有没有条目、页面上录过没有。
候选歌要过三道关才写进页面：

1. **译文确实存在**：`USE_ATWIKI = False` 时看**网易云**——歌名对上（含 alias）、
   `tlyric` 和原文对得上（`translation_matches_original`）。
   贡献列表写的是**中文译名**，拿它搜会撞上同名的非 Vocaloid 歌
   （2026-10-28：`想象` → 鲜于贞娥 的韩国歌、`受害者` → 乐队 TEENAGE DISASTER，
   两行都被配错了 P主）。所以：

   | 情况 | 判定 |
   | --- | --- |
   | 先用大家族模板里的**原名**搜（`navbox_pairs`，`[[条目名\|原名]]` 取别名） | 对上原名 → **够具体，直接认**（不要求音源名，网易云只挂 P主 也照收） |
   | 原名搜不到，再用列表里的名字搜 | 只对上笼统的名字 → 还要求结果里出现**音源名**（`candidate_has_synth`：`初音ミク` / `vocaloid` …），否则当同名别的歌跳过 |
   | 模板里没给别名（`[[想象]]` 这种，原名就是列表名） | 等同上一行：要音源名 |

   `is_vocal_synth` 也收紧了：短名（`リン`、`IA`）只认完全相同，长名（`初音ミク`、
   `vocaloid`）才允许子串，`カタリン` 这种 P主 名不会被误判成音源。
   **已经存在的行**填来源走的是另一条路（`lookup_netease`，按 P主 核对），完全没动。
2. **P主 说得清**：网易云这类投稿由 P主 自己上传，歌手位就是 P主；若歌手位只有音源名
   （`初音ミク` / `IA` / `flower` …），**不补这一行**（`P主` 那列不能瞎填）。
3. **站内确实还没有条目**（`song_has_article`）：活动清单里那个「已创建」标记会过期，
   不能只信它。先按完整标题查；查不到再按去掉末尾括注的名字查一次（清单写
   `烏滸の沙汰（なきそ）`、条目叫 `烏滸の沙汰`），这次要核对条目的 `|P主 =`：
   P主 一致 → 同一首歌，不补；条目没写 P主 → 也不补（重复行比缺行更难发现）；
   P主 明确不同 → 是另一首歌，照常补。
   2026-10-28：`烏滸の沙汰`、`オリフィスに殉ず` 本来就有条目，却因为是「清单没标已创建」
   被补了行——现在这一关会拦下。`prune_entries` 同样按去掉括注的名字兜查，
   所以已经补错的行跑一次 `--prune-only` 就会删掉。

AtWiki 恢复后（`USE_ATWIKI = True`）仍走原来那条更严的路：本赛季大家族模板里必须有这
首歌、曲名必须是日文原名、`作曲：` 与括号注记一致、**投稿年 = 赛季年**；那时的来源引
歌词wiki 页面。2026-10-22 的血泪账见下。

补进去的行按名次插入对应赛季的表格，`条目状态` 一律 `{{color|#FF0000|未创建}}`，
`翻译来源` 写核实到的那个来源。

补行时每一首都会新起一行（一行只能填一侧），所以补完之后还要**配行**：`pack_rows()`
把同一张表里「只有左半边」和「只有右半边」的行按顺序配成两侧各一首，行数减半。
2026-10-28 的 `2022秋` 就是没这一步，左栏堆出三十多行空白（每首 ROOKIE 各占一行）。
`--season` 时只整理指定的那几届的表格。每轮最多补 10 行
（`--max-add`）；`--season` 可以把范围限定到某一届，也**不会**取消补行：

```bash
# 只给 2022秋 补行，先干跑看清要加什么（不改页面）
python bots/vocaloid_collection_translations.py --season 2022秋 --add-missing --max-add 200

# 确认后写页面
python bots/vocaloid_collection_translations.py --season 2022秋 --add-missing --max-add 200 --write
```

**「删错行」不受 `USE_ATWIKI` 影响**：`drop_wrong_rows` 只做「证明它错」的核对（页面里
那支 niconico 视频的投稿年 ≠ 赛季年份），命中且这一行的 P主 正是那一页的 `作曲：`
时整行删掉（名次、曲名、P主、来源都是那次错配编出来的）；P主 对不上的只清「翻译来源」。
别人手写的行、查不到投稿日的行一律不动。


搜集库只收「外站已经有译文」的歌，所以每轮还会拿活动清单反查一次：

| 数据 | 来源 | 用途 |
| --- | --- | --- |
| 赛季 / 赛道 / 名次 / 曲名 / 是否已有条目 | [[Vocawiki:贡献列表/The VOCALOID Collection]] 的各赛季表格 | `[[曲名\|名次]]` = 还没条目，`{{colorlink\|#色\|曲名\|名次}}` = 已被谁创建 |
| 条目名 ↔ 日文原名 | `Template:The VOCALOID Collection2023春` 等 12 个大家族模板 | 拿日文原名才能和 AtWiki 页面名对上 |
| 译文与 P主 | AtWiki 页面（`作曲：`→P主，`翻譯：`→译者） | 唯一允许自动补录的证据 |

**补录的关卡**（只靠「页面名对上」不算——同名不同曲在歌词wiki 上到处都是）：

1. 这首歌必须出现在**本赛季**的大家族模板里（`navbox_titles`）；
2. 曲名必须是**日文原名**（含假名），或者带括号注记 —— 纯中文 / ASCII 曲名对上的
   多半是别的歌，而且模板里的 `[[Femme Fatale|femme fatale]]` 后半段只是显示文字，
   不能当日文名用；
3. 带括号注记时（`Colors(kouta)`、`月光(春风哈娜)`），AtWiki 的 `作曲：` 必须就是
   括号里那位；
4. **投稿年必须等于赛季年份**（`atwiki_year_ok`）：VCCL 只收新曲，而歌词wiki 上
   大量同名老曲。`死亡フラグ` 的 p/3460 是 コーチP 2011-05-14 的投稿（sm14446365），
   却被补进了 2022秋；同一批里 `PANDORA`（2010）、`リフレイン`（2011）、
   `Femme Fatale`（2011）也是这样。查不到投稿日就不补。`Remix` / `Cover` /
   `再解釈` 这类改曲条目的译文本来就挂在原曲页面上，不做这一项。

2026-10-22 的血泪账：首版只按页面名匹配，补的 10 行里 6 行是「同名不同曲」
（`Colors(kouta)`→骨盤P 的 Colors、`Libra(mira)`→Eon 的、`Yellow(shu)`→kz 的、
`Flashback(暖炉P)`→梅とら 的、`Life(kurara)`→アウトプットP 的、`月光(春风哈娜)`→
はるまきごはん 的）；加上第 2 条以后，`PANDORA` / `Femme Fatale` 也被撤回了
（它们只有同名，核对不了 P主）。两笔都整笔撤回过。第 4 条是最后一轮补齐的：
全量反查 15 首「本赛季模板里有、AtWiki 也有同名页」的候选，只有 `Cowgirl`
（2023春，投稿 2023-03-18）年份对得上，其余 14 首全是 2008–2017 年的同名老曲。

判定「已录入」有四种情况，任一命中就跳过：同赛道名次已存在、`{{注|N|总榜为第M}}`
里记过这个总榜名次（同一首歌用 ROOKIE 行录入过，不能再补一行 TOP100）、曲名在页面上、
贡献列表里已经标成「已创建」（有条目的歌不属于搜集库——2026-10-22 页面上「创建后就
手工删行」的做法就是这样）。

补进去的行按名次顺序插入对应赛季的表格，只写有内容的那一侧（另一侧留空，和页面上
空半边的行一致），`条目状态` 一律 `{{color=#FF0000|未创建}}`。每轮最多补 10 行
（`--max-add`），方便逐条 review。活动清单缓存 7 天（`data/vocaloid_collection_seasons.pickle`）。

```bash
python bots/vocaloid_collection_translations.py --add-missing            # 干跑，看会补哪些
python bots/vocaloid_collection_translations.py --write --add-missing --max-add 3
```

```bash
source ~/pyvenv/bin/activate
cd ~/Vocawiki-bots

# 干跑：只打印将要做的改动
python bots/vocaloid_collection_translations.py

# 小批量试跑，确认结果再放开
python bots/vocaloid_collection_translations.py --write --limit 20

# 正常情况下交给定时任务，手动一般不需要跑全量
python bots/vocaloid_collection_translations.py --write
```

`data/` 里的缓存别随手删：删了下一轮会把整页重查一遍（Toolforge 上要跑很久），
但不会写坏页面。

## 13. 动员令计分（每小时，2026-12-01 起）

维护 2027 年冬动员令的两个页面：

| 页面 | 内容 |
| --- | --- |
| `Vocawiki:动员令/2027年冬/计分板` | 每人一个二级节，按类别（`=== 创建歌曲 ===` …）逐条列 `#[[页面]]（+1.50）` |
| `Vocawiki:动员令/2027年冬/排行榜` | 由计分板汇总出的 `wikitable sortable`，固定 7 列 + 总分 + 合计行 |

计分口径来自 [[Vocawiki:动员令/2027年冬/计分规则]]（2026-11-21 与活动主办方确认，
2026-12-04 按 [[Special:Diff/292667]] 修订）：

| 类别 | 判定（`/计分板` 上那张表） | 分数 |
| --- | --- | --- |
| 创建歌曲 | ns0 新建 / 从用户页移动，属「使用X的歌曲」分类，且正文里有歌词（内联 `{{LyricsKai…}}`，或转写 `{{歌词:曲名}}` 这类模板，模板里是 `LyricsKai`） | 1.5 |
| 歌词翻译 | 摘要含「翻译歌词 / 歌词翻译 / 歌詞翻譯 / 翻譯歌詞」，取 `translated` 字节；分数**记在页面上写明的译者名下** | 字节 / 150 |
| 歌词注音 | 摘要含「歌词注音」 | 0.2 |
| 创建榜单 | 属 `Category:榜单` 分类树下的任一分类（周刊 / 外语排行榜的日刊·月刊·周刊 / Biliboard / NICONICO TOP20 / 月刊 TOP30 / 年榜…）；`…/门番`、`…/冠军曲`、`…/成就` 这类辅助页不算 | 按系列查表，见下 |
| 创建大家族模板 | ns10 新建，属 `Category:P主模板` / `Category:<歌姬>模板`（→`虚拟歌手模板`）/ **直接在 `Category:虚拟歌手模板` 下**（如 `Template:Lily`）；**门槛**：≥2 个指向条目（ns0）的**蓝链** | 列举出来的条目链接数 / 10（不含模板自身标题那个 P主 链接，也不含年份子页 `{{X/2009}}` 已经列过的） |
| 创建P主/歌姬/引擎条目 | ns0 新建，属 `P主` / `音声合成软件` / `演唱会` / `音乐专辑` / `活动` / `概念` / `用语` / `XX角色`；按**创建那一版**的字节算 | 有效字节 / 200 |
| 内容扩充 | 摘要含「内容扩充」，该笔原始增量 ≥ 500 字节 | 有效字节增量 / 200 |

**榜单分值按系列查表**（`RANKING_SERIES_POINTS`）。规则原文：「按榜单的内容多寡来分别取分…
只有主榜的算10分，有双榜单的算15分，而U榜这种有两个榜单以上的改成20分，年刊则为30分。
特刊交给主持人复核处理，默认为20分。」先看页面变体、再看系列前缀：

| 判定 | 分数 | 例 |
| --- | --- | --- |
| 含「特刊」 | 20（默认值，主持人复核后可改，改过的机器人不覆盖） | `虚拟歌手外语排行榜特刊25` |
| 含「上半期 / 下半期 / 半年度」 | 10 | `NICONICO VOCALOID SONGS TOP20/2026上半期` |
| 含「年刊 / 年榜 / 年度」 | 30 | `年刊虚拟歌手外语排行榜2025`、`Biliboard2024术力口年榜TOP50` |
| `周刊VOCAL Character & UTAU排行榜`、`周刊VOCALOID & UTAU排行榜`、`周刊UTAU排行榜` | 20 | U刊（两个榜） |
| `周刊·月刊·日刊虚拟歌手外语排行榜` | 15 | 主榜 + 新曲榜 |
| `虚拟歌手外语排行榜`（主页面 / 没标期的） | 20 | 按特刊默认值 |
| `NICONICO VOCALOID SONGS TOP20`、`Biliboard术力口周榜` / `Biliboard` / `Bili Board`、`月刊VOCALOID TOP30`、`月刊MikuMiku排行榜`、`周刊MikuMiku排行榜`、`不定期刊*`、`增刊VOCALOID排行榜` | 10 | 只有主榜 |
| 表里没有的新系列 | 10 + 日志警告 | 复核后补进 `RANKING_SERIES_POINTS` |

注意 **`NICONICO VOCALOID SONGS TOP20/2026年`、`/2025年` 这类年度页按 10 分**（2026-12-06 反馈）：
它们和同系列的期数一样只有一个榜，所以「年刊」只认**明确的字眼**（年刊 / 年榜 / 年度），
不按「结尾是 `…2026年`」猜。

**大家族模板：门槛看蓝链，计分看列举的链接**（`article_links_in_template`）：
前提是 `is_navbox_template` 认得出它——`Category:P主模板`，或歌姬模板的两条路：
`Category:<歌姬>模板`（父分类 `虚拟歌手模板`，如 `Category:初音未来模板`）与**直接**
挂在 `Category:虚拟歌手模板` 下（`Category:虚拟歌手模板` 有 50 个这种直接成员，如
`Template:Lily`、`Template:ZOLA PROJECT`；2026-12-13 反馈：只认前者时 `Template:Lily`
压根不会被记分）。
规则页 §大家族模板 是两条——「每10个链接（至歌曲条目和专辑）计1分」和「**至少有2个**
指向不同歌曲/P主条目的蓝链」。所以 `site.preloadpages` 批量查出来的**蓝链**只用作门槛，
分值按**列举出来的链接数** / 10 算（模板自身标题那个指向 P主 自己的链接不算作品，不计入基数；
但门槛按字面算，它也是蓝链就计入——`Template:Kono` 只有 `月降夜` 一个作品蓝链，
加上自身的 `Kono` 才够 2 个）。曾经把两者混成一个数：`Template:Sun Fuji` 列了 15 首作品、
但只有 2 首已建条目，于是 `2 ÷ 10 = 0.20`（2026-12-08 反馈），按规则应为 `15 ÷ 10 = 1.50`。

**家谱拆成年份子页时，父模板只算自己列的链接**（`_family_subpage_links`）：`Template:巡音流歌`
正文只有 `{{巡音流歌/2009}}` … `{{巡音流歌/2026}}`，每个年份子页又各自记一条创建分
（同一个「创建大家族模板」类别）。`get_links_in_template` 会 `expand_text`，父页按展开结果
数出 624 个链接记 +62.00，18 个子页合计另有 +69.50（2026-12-12 反馈：同一批页面被记了两遍）。
现在父页先找出 `{{<本模板>/…}}` 形式的转写，把子页已列举的链接从基数里扣掉；纯靠子页拼装的
父模板因此算 0 分（列举 0 个、蓝链只剩导航框标题那一个，够不上 2 个的门槛），只有父页自己
列出的作品才计分；重算时这种 0 分的行会被**直接删掉**（`rescore_lines`，不留 `+0.00`，
删完的空小节连标题一起去掉），评委手改过的行照旧不动。非子页的转写（`{{links}}`、
`{{Navbox}}`）照旧展开。

**歌词写在独立模板里也算歌曲**：voca.wiki 上大量条目把歌词放在 `Template:歌词:曲名`
（站上 1.1 万个页面这样写），正文只留 `{{歌词:曲名}}`，没有内联 `{{LyricsKai}}`。
`has_lyrics` 先看内联，再看这种转写——并且真的读一遍目标模板确认里面有 `LyricsKai`，
不靠名字猜（2026-12-02 反馈的 `爱的赋格曲/根気P` 就是这样，之前判成「不是歌曲」）。
结果按页面标题缓存在进程内，没有内联歌词的页面才会多一次请求。

**榜单按分类树判定**：`ranking_categories()` 从 `Category:榜单` 往下走两级子分类
（跳过 `榜单统计` 那一支），进程内缓存，查不到时退回静态名单。所以外语排行榜的
日刊 / 月刊 / 周刊、Biliboard、NICONICO TOP20、月刊 TOP30、年榜都算。
`…/门番`、`…/冠军曲`（含 `/冠军曲/旧周刊` 这种嵌套）、`…/成就`、`…/统计`、
`…/周刊梗及术语`、`…/片尾环节总结` 是辅助页，不算。

**歌词翻译记给页面上写明的译者**（`translation_annotators`）：条目信息栏里的
`*翻译：{{User|月隐夜色}}` / `*翻譯：[[User:…|…]]` / `*译者：某某` 都认（一行多个用
`、，/` 分隔，行尾 `<ref>` 忽略）。所以：

* 编辑者不是署名的译者时 `vj_translate` 不记给他（`肠肝胆` 页面写的是月隐夜色，
  Zhoumou 摘要里的「翻译歌词」不该拿分）；
* 署名者从没编辑过这一页也照样拿分（`PANI PANI` 是 Kim8394 建页时把 Kuukigyo 的署名
  一起带进来的）；
* 计分板上错位的旧行会搬到署名者名下（`relocate_translation_lines`），署名者已经有
  同一页的行时不重复加；
* **补分只补活动期内建立 / 转正的页**（`new_in_window`）：活动前就存在的译文不再记一次。
  `Poltergeist(Noz.)` 的译文 2026-07-11 就在页面里了，Kuukigyo 活动期内一次都没编辑过它，
  只因为 12-08 有人在主命名空间里改了个名、页面进了候选，就被按署名补了 +11.88
  （2026-12-08 反馈）；现在这种页只打印「活动期前就有，不补分」。
  同名规则不影响 `Peace` 这类活动期内真的加了译文的条目——那条走 `vj_translate`（摘要写
  「歌词翻译」），不靠补分；
* 署名写的是没报名的人时谁也不记——不把分数记到参与者以外。

**搬运 / 导入的页面不算「创建」**：摘要里同时出现「搬运 / 搬運 / 导入 / 導入 / 摘自」和
站名（萌娘百科 / 萌百 / zhmoe / moegirl / 维基百科 / wikipedia / wiki）时，这一版的新建
不计入任何「创建…」项（`is_imported_creation`）。那些条目在源站早就存在，搬过来不是
这次活动里「创建」的——例如 2026-11-30 反馈的
`rev 278816`（`搬运自[[zhmoe:星星，偶尔闪烁|萌娘百科]]，依CC BY-NC-SA 4.0 导入(by. [[User:Touhoupikachu]])`）。
只挡「创建…」项：搬运之后本人再做的翻译 / 注音 / 内容扩充照旧计分（那是后续编辑）。
两个关键词必须**同时**出现——只看「导入」会误伤「导入图片」，只看「搬运」会误伤
「搬运页面 [[User:甲/沙盒]] 到主命名空间」。要破例就在计分板上手工加一行，
机器人不会覆盖人工加的行。

**P主条目按「最后一次进入主命名空间那一版」计分**（`article_creation_points` / `creation_revision`）：
在页面历史里找 `移动页面[[User:…]]至[[主命名空间…]]` 的版本——那是草稿转正的那一刻，正文就是
移进来的内容。取**最后一次**转正，并且**排除 User→User 的草稿改名**；找不到（一开始就建在
主命名空间）才用页面第一版；主命名空间之间的普通改名不算「创建」。条目后来被扩充的部分另有
「内容扩充」一项，所以不读当前版本。

为什么不按第一版：`大漠波新` 是 12-05 03:11 在 `User:Kuukigyo/草稿/dmbx` 里以 **566 字节**
开的头，写到 44,070 字节才在 06:25 转正——按第一版算只有 **2.83** 分（2026-12-06 反馈）。
按转正那一版算才对（≈51 分）；那 25 笔草稿编辑摘要全是空的，拿不到「内容扩充」的分。
同样的情况还有 `Sa骨`、`奏`、`Kono`、`Pinata`（都是草稿转正）。

为什么取「最后一次」：`EasyPop` 12-06 15:14 手滑把 21 字节的草稿转正到 `一滴P`（随即清空），
中间还有一笔 `User:…/一滴P` → `User:…/EasyPop` 的**草稿改名**（不是转正），真正的转正是
12-08 的 **57,276 字节**。按「第一条」算只记 0.10 分（2026-12-08 反馈）。
其它 12 条 P主 行都只有一次转正，取最后一次不改变它们的分值。

**有效字节**（`count_bytes`）：原始 UTF-8 字节减去 `Producer_Song` 的 3/4（机械填表），
再减去 `{{playlist}}` / `Tracklist`（专辑列表）/ `Album Infobox`（专辑信息栏）的 9/10
（规则原文：「可以自动生成且工作较机械，因此只计算十分之一的字节数」，2026-12-04 由
「一半」改来）。「日语原文照抄」「没有来源」「是不是机翻」这些机器人判不了，由评委复核；
评委直接在页面上改分、加行都会被计入总分。

两类模板会**套在一起**（P主 条目把二十多个 `{{Producer Song}}` 装进 `{{Playlist}}`），
所以折扣按区间算、同一批字节只扣一次（取更重的 3/4），`playlist` 只对「不在作品行里」
的部分扣 9/10。直接把两边的字节数相加会重复扣：`Pinata` 就是 12679 − 10537×3/4 −
10678×1/2 = −563 → 截成 0 分；按区间算是 4706 → **23.53**。

页面结尾漏写一个 `}}` 时解析器认不出外层模板，折扣会整段失效（`Sa骨` 的创建版本第一行
是 `{{Playlist|`，692 个作品行全在里面，却一个子儿都没扣）。`_unclosed_spans` 对这种
「名字出现了但认不出模板」的情况按「从那对 `{{` 到文末」补齐。

几点实现细节：

* **每次合格编辑各记一行**（与上游一致）。同一页翻译了两次就有两行，评委可以删掉多余的；
  完全相同的行会被跳过，重跑不会翻倍。
* **`--refresh` 只补缺失的行**：重扫历史会按**现在的**字节口径重算同一次编辑，数字可能与
  当年写下的略有出入（`东京真中` 的「内容扩充」会算出 +4.88 / +4.76 两个值），直接追加就会
  给同一次编辑记两行、分数翻倍。所以刷新时按「人 + 类别 + 页面」跳过页面上已有的行
  （`drop_known_additions`）——已经在页面上的分值留给评委或 `rescore_lines` 处理。
* **同一个页面只算一次**：「创建…」类别里按页面去重（重定向折到目标页之后再比）。
  改名 / 移动之后重扫、标题翻译都会让同一页冒出第二行——`梓-赤月` 的
  `大江戸フラワー`（11:27 建，13:58 被 `RCZJK02` 移到 `大江户之花`）就是这样被记了两遍。
  机器人每轮把记分行里的重定向折到目标页（一次批量 `redirects=1` 查询），折完重复的删掉。
* **`（+0.00）` 的行不写也不留**：算出 0 分说明字节数算塌了，留在页面上只会误导评委。
* **排版**：每轮把连续空行压成一个、去掉末尾空行（`tighten_layout`）。以前
  `_add_lines_to_category` 只挪插入点、不删旧空行，几轮下来一个小节能堆 3–4 个空行，
  被人工清过一次（`diff 287836 → 287908`）。
* **增量状态**在 `data/vj2027winter_mobilization.pickle`：记住每人上次扫到的时间，
  只处理之后的编辑；新报名的人从活动开始（2026-12-01 00:00 +0800）起算。
  `--refresh` 可以重扫，但不会重复写行。
* **重算记录也在同一个 pickle 里**（`__RESCORED`，形如
  `{类别: {页面: {"points": 分数, "revid": …}}}`）：每轮把「创建榜单」「创建大家族模板」
  「创建P主…」里**机器人自己写的**行按当前规则重算，判据是「记录里的分值 == 页面上的分值」
  （说明这一行还是机器人写的、没人碰过）。**评委改过的行（值不一致）和没有记录的行
  （多半是评委手工加/改的）一律不动**，也不写记录——规则以后再怎么变，评委的分值永远优先。
  日志会报「N 行没有机器人写入记录，未重算」；要让某行按规则重算，删掉那一行即可，
  下一轮会重新算出来并记下。`特刊` 就这么处理：程序默认 20，主持人复核改成别的值之后
  机器人不再覆盖。
* **一次性补记录**：规则改了口径、而历史行还没有记录时（例如 2026-12-08 修正大家族模板
  计分基数那次的 11 行），手动跑一轮加 `--seed-rescore 类别 --seed-only-page 页面`——
  它把该类别里「没有记录」的那几个页面按当前规则重算并补上记录。**一定要给
  `--seed-only-page`**：整类放开会把评委手工加的行一起重算（试跑时 `Una-Chance!` 的两行就被
  改掉了）。日常定时任务两个参数都不带。

  ```bash
  toolforge jobs run mobilization-seed --image python3.13 --wait \
    --command "./Vocawiki-Bots/deploy/toolforge/run-mobilization-tally.sh \
      --seed-rescore 创建P主/歌姬/引擎条目 --seed-only-page EasyPop"
  ```
* **时间窗口写在脚本里**：Toolforge 的 cron 不能指定开始日期，所以 job 现在就可以载入，
  12-01 之前每小时空跑一次（日志写一句「活动还没开始」）。
  `--ignore-window` 是预演用的：不看窗口，抓到的编辑全算（活动还没开始时想看效果就靠它）。
* 排行榜的用户名写成 `-{[[U:某某|某某]]}-`（语言转换器不转用户名）。
* **类别名 2026-12-01 改过**：`创建周刊` → `创建榜单`（规则页把「周刊」一节改名为「榜单」，
  周刊 / U刊 / 不定期刊 / 增刊都算）。页面上若还留着旧标题的小节，`LEGACY_CATEGORIES`
  会把它归到 `创建榜单` 名下，排行榜不会因此多出一列；评委手动写的小节标题也照此处理。

手动跑一次（不写维基，只把两个页面写成文件；活动还没开始时加 `--ignore-window --refresh`，
把历史编辑也算进来以便先看效果）：

```bash
cd ~/Vocawiki-bots
~/pyvenv/bin/python -m bots.mobilization_tally --out-dir /tmp/vj-preview
less /tmp/vj-preview/计分板.wikitext /tmp/vj-preview/排行榜.wikitext
```

确认无误后去掉 `--out-dir`、加 `--write`：

```bash
toolforge jobs run mobilization-now --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-mobilization-tally.sh"
```

> 活动结束（2027-02-15 23:59）后脚本会自动停止写页面；之后需要改分就手动改计分板，
> 再跑一次 `--ignore-window --write` 让排行榜跟上。

## 更新代码

**先 `become <工具名>`**（同第 7 节）：`~/Vocawiki-bots` 和 `toolforge jobs` 都只
存在于工具账号里。在个人账号下 `cd ~/Vocawiki-bots` 会直接报
`No such file or directory`（那里的 `~` 是你的个人 home），`toolforge jobs` 也会
因为找不到工具账号的 kubeconfig 而失败。

**第一次部署（工具账号里还没有仓库）**——用 git 装，不依赖 curl（有的跳板机 curl 是精简版，`-fsSL` 会被拒绝）：

```bash
# 1) 看工具账号真正的 home（工具名就是 become 后面那个）
ssh zgyx-0717-rjbt@login.toolforge.org 'become vocawiki-contrib -- getent passwd vocawiki-contrib'

# 2) 按上一步给出的 home 克隆（下面假定是 /data/project/vocawiki-contrib）
ssh zgyx-0717-rjbt@login.toolforge.org \
  'become vocawiki-contrib -- git clone https://github.com/TimeRen/Vocawiki-bots.git /data/project/vocawiki-contrib/Vocawiki-bots'

# 3) 拉代码 + 修权限 + 校验 + 重载四个定时任务
ssh zgyx-0717-rjbt@login.toolforge.org \
  'become vocawiki-contrib -- /data/project/vocawiki-contrib/Vocawiki-bots/deploy/toolforge/sync.sh'
```

第 2 步若报 `destination path ... already exists`，说明仓库早就有了，改成
`git -C <那个目录> pull --ff-only`（`sync.sh` 自己也会 pull，所以也可以跳过第 2 步
直接跑第 3 步）。

`curl` 能用的机器上也可以用一键版：

```bash
ssh zgyx-0717-rjbt@login.toolforge.org \
  'become vocawiki-contrib -- bash -lc "curl -fsSL https://raw.githubusercontent.com/TimeRen/Vocawiki-bots/main/deploy/toolforge/bootstrap.sh | bash"'
```

`bootstrap.sh` 会自己找工具 home、没有仓库就 clone、已有旧 clone 就 pull，最后交给
`sync.sh`；clone 失败时按报错给出处置。

**以后更新（推荐）**：

```bash
# 从你自己的机器上（不用先 ssh 进去）
ssh zgyx-0717-rjbt@login.toolforge.org \
  'become vocawiki-contrib -- /data/project/vocawiki-contrib/Vocawiki-bots/deploy/toolforge/sync.sh'
```

或者登上跳板机、进工具账号之后再跑（在哪个目录都行，脚本按自己的位置找仓库）：

```bash
become vocawiki-contrib
/data/project/vocawiki-contrib/Vocawiki-bots/deploy/toolforge/sync.sh
```

> **别在外面用 `~/Vocawiki-bots/...` 调用**：`become … -- bash -lc "~/…"` 里的 `~`
> 展开成的仍是**你的个人 home**（`/home/<用户名>`），工具账号进不去那里，只会得到
> `bash: /home/<用户名>/Vocawiki-bots/...: Permission denied`。要么用上面的绝对路径，
> 要么先 `become` 再执行。

`sync.sh` 依次做四件事，全部幂等：

1. `git pull --ff-only`（先列出有哪些新提交；本地有改动挡住合并就打印出来并停下）；
2. 把 `deploy/toolforge/*.sh` 补回可执行位（`exitcode 126` 的成因）；
3. 校验 `jobs.yaml`：YAML 能解析、每个 `command:` 指向的脚本都真的存在（写错是
   `exitcode 127`）；
4. `toolforge jobs load deploy/toolforge/jobs.yaml` 并 `jobs list`。

其它用法（`SYNC` 指上面那个绝对路径）：

```bash
$SYNC --dry-run    # 只打印会做什么，不改任何东西（jobs list 这种只读命令照跑）
$SYNC --verify     # 顺带跑一轮 translations 的干跑，确认链路通
```

想手动分步做也可以：

```bash
cd ~/Vocawiki-bots && git pull
toolforge jobs load deploy/toolforge/jobs.yaml
```

如果 `git pull` 报 `Your local changes ... would be overwritten by merge`，看一眼
改动是什么：

```bash
git diff --stat
git diff                         # 只有 "old mode 100644 / new mode 100755" 就放心丢
git checkout -- deploy/toolforge/          # 整个目录一起丢，别只丢报错点名的那两个
git pull
```

那是早前 `chmod +x` 造成的**权限位**改动（仓库里已经带可执行位了，不再需要
手动改）。丢掉它不会有损失；`git pull` 之后脚本仍然是可执行的。

想彻底不再被权限位挡住，可以让这个 clone 忽略它（只影响本地）：

```bash
git config core.fileMode false
```

## 注意

- **job 的工作目录是工具 home**（`/data/project/<tool>`），所以 command 里的
  路径都要以 `./Vocawiki-bots/` 开头；脚本内部会自己 `cd` 进仓库。
- 代码必须 clone 在 `~/Vocawiki-bots`。想放别处就设 `VOCA_REPO` 环境变量
  （`toolforge envvars create VOCA_REPO /data/project/<tool>/某目录`）。
- 改了 `jobs.yaml` 后重新 `toolforge jobs load`；同名 job 定义有变化会被替换。
- 新增依赖时重跑第 4 步的引导脚本（会重建 venv）。
- `data/` 是创建者缓存，会随仓库目录一起留在共享存储上，别删（删了只是变慢）。
- 想用环境变量传密钥可以用 `toolforge envvars`，但本仓库读的是
  `user-password.py`，两种方式选一种即可。
- GitHub Actions 在每小时 :47 运行；Toolforge 在 :17 运行。两边均单次完整扫描，
  不依赖 `recentchanges` 增量列表，也不会常驻轮询。
- 若部署在普通 Linux 主机而非 Toolforge，可用 `deploy/voca-contributions.service`
  与 `deploy/voca-contributions.timer` 配对；启用 timer，不要再用常驻重启服务。

## 排错

### `fatal: not a git repository (or any parent up to mount point /mnt/nfs)`

`/data/project/<工具名>/Vocawiki-bots` 这个**目录在，但没有 `.git`** —— 不是 clone
出来的（clone 被中断，或者文件是拷过去的）。这时 `git pull` 无从谈起，`sync.sh`
也还没在里面。先把旧的挪到一旁、重新 clone，**密码与缓存搬回来**：

```bash
ssh <用户名>@login.toolforge.org \
 'become vocawiki-contrib -- bash -lc "cd /data/project/vocawiki-contrib &&
   ls -la Vocawiki-bots | head -20 &&
   mv Vocawiki-bots Vocawiki-bots.bak &&
   git clone https://github.com/TimeRen/Vocawiki-bots.git Vocawiki-bots &&
   cp -p Vocawiki-bots.bak/user-password.py Vocawiki-bots/ 2>/dev/null;
   mkdir -p Vocawiki-bots/data && cp -a Vocawiki-bots.bak/data/. Vocawiki-bots/data/ 2>/dev/null;
   bash Vocawiki-bots/deploy/toolforge/sync.sh"'
```

`deploy/toolforge/bootstrap.sh` 里也有同样的分支（检测到「目录存在但没有 `.git`」
就自动挪开 + clone + 搬回密码与 `data/`），确认无误后 `Vocawiki-bots.bak` 可以删。

### `KubernetesConfigFileNotFoundException` / `Failed to load configuration, did you forget to run 'become <mytool>'?`

`toolforge jobs` 是在**个人账号**下跑的，读的是个人 home 里不存在的
`/mnt/nfs/labstore-secondary-tools-home/<用户名>/.kube/config`。先切进工具账号：

```bash
become <工具名>
toolforge jobs list          # 能看到任务才算进去了
```

`become: no such tool '<工具名>'` 说明工具还没建好，等几分钟；刚建完工具还要
**退出 SSH 重登**一次。

### `You were added to the group tools.<工具名> after you started this login session.`

工具组建好之前你就登录了，当前这轮 SSH 会话里还没有这个组，所以 `become` 用不了。
**退出 SSH 再重新登录**即可（`exit` 后重新 `ssh ...@login.toolforge.org`）。
在跳板机上 `newgrp` 之类是无效的，必须重开会话。

### `shell-init: error retrieving current directory: getcwd: ...`

当前目录已经被删掉了（比如站在 `~/Vocawiki-bots` 里执行了 `rm -rf ~/Vocawiki-bots`）。
先 `cd ~` 回到 home 就好，之后的相对路径也会重新变正确。

### `chmod: cannot access '.../user-password.py': No such file or directory`

那一行是**重定向失败**，不是 `chmod` 的问题：目录 `~/Vocawiki-bots` 不存在，
bash 连文件都建不出来，后面的 `chmod` 自然找不到它。通常是代码没 clone 到工具
home（clone 到了个人 home 就会被 `become` 挡在外面），或者 clone 那一步根本没成功：

```bash
ls ~/Vocawiki-bots/bots/vocaloid_collection_contributions.py
```

没有就先 clone，再 `./deploy/toolforge/preflight.sh` 复核：

```bash
git clone https://github.com/TimeRen/Vocawiki-bots.git ~/Vocawiki-bots
```

### 干跑日志里没有 `已登录：Renjian-bot`

正常。`--dry-run` 不登录（`run_once()` 只在 `--write` 时才 `ensure_login()`），
它只验证链路能不能跑通。要确认凭据，去掉 `--dry-run` 再跑一次（见第 5 步）。

### 日志开头有一句 `./deploy/toolforge/...: not found`

日志文件是**跨次运行追加**的，那句话是之前用错路径那次的残留。重新跑一次看
文件末尾，或先删掉再跑：

```bash
rm -f ~/dryrun.out ~/dryrun.err
```

### 定时 job 显示失败

先看任务日志；更新代码或 `jobs.yaml` 后重新载入定义：

```bash
tail -50 ~/hourly.err           # 旧脚本没合并流时错误在这
toolforge jobs load ~/Vocawiki-bots/deploy/toolforge/jobs.yaml
toolforge jobs list
```

如果旧版 `watcher` 仍存在，需先执行 `toolforge jobs delete watcher`，否则它会继续常驻。

### job 显示 `completed` 但 `工具名.out` 是空的

pywikibot 的 `output()` 写 **stderr**，而 Toolforge 的 `filelog-stdout` 只收
stdout，所以内容全在 `工具名.err` 里。entry 脚本现在用 `2>&1` 合并了，但如果你
在用旧版脚本（没 `git pull`），直接看另一个文件：

```bash
tail ~/dryrun.out        # 可能是空的
tail ~/dryrun.err        # 真正的内容在这里
```

### `git pull` 报 `Your local changes ... would be overwritten by merge`

本地对同一批文件有改动，Git 拒绝覆盖。最常见的是**权限位**：早前按旧说明跑了
`chmod +x deploy/toolforge/*.sh`，而仓库里这些脚本当时是 644，于是产生改动。

```bash
git diff --stat
git diff                                  # 确认只有 old mode 100644 / new mode 100755
git checkout -- deploy/toolforge/          # 整个目录一起丢：chmod +x 是批量加的
git pull
git config core.fileMode false             # 可选：以后忽略权限位改动
```

仓库现在已带可执行位（100755），不需要再 `chmod +x`，也就不会再撞上这个。
**`git pull` 失败时不要直接 `toolforge jobs load`**：那会用旧的 `jobs.yaml`
（路径是 `./deploy/...`）重建 job，于是又回到 `exitcode 127`。

### job 报 `exitcode 127`（Status: Failed for 3s）

命令找不到。job 的工作目录是**工具 home**，不是仓库目录，所以
`--command "./deploy/toolforge/run-once.sh"` 找不到文件。要带上仓库那一层：

```bash
toolforge jobs run dryrun --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-once.sh --dry-run"
```

同样的原因也适用于 `jobs.yaml` 里的 `command`（已写成 `./Vocawiki-bots/...`）。
先看错误日志确认：

```bash
cat ~/dryrun.err
```

### `Unable to parse yaml file 'deploy/toolforge/jobs.yaml'`

先看是不是**路径**写错了：`toolforge jobs load` 是在**当前目录**找文件，站在工具
home（`~`）下写 `deploy/toolforge/jobs.yaml` 是找不到的，而它把「文件不存在」也报成
「无法解析 YAML」。先 `cd ~/Vocawiki-bots`，或者直接写全路径：

```bash
toolforge jobs load ~/Vocawiki-bots/deploy/toolforge/jobs.yaml
```

确认文件在、内容也正常：

```bash
ls -l ~/Vocawiki-bots/deploy/toolforge/jobs.yaml
grep -c "^- name:" ~/Vocawiki-bots/deploy/toolforge/jobs.yaml    # 现在应该是 3
```

### job 报 `exitcode 126`（Status: Failed for 3s）

和 `127` 不同：文件找到了，但**没有可执行位**（`-rw-r--r--` 而不是 `-rwxr-xr-x`），
shell 报 `Permission denied`。新加的 entry 脚本如果在 Windows 上提交，很容易漏掉
可执行位。仓库里修好并推上去之后，在工具账号里 `git pull` 就会带上权限：

```bash
git update-index --chmod=+x deploy/toolforge/run-once.sh   # 在本地仓库里做
git commit -m "Make the entry scripts executable" && git push
```

临时救急也可以直接在工具账号里 `chmod +x ~/Vocawiki-bots/deploy/toolforge/*.sh`。
核对记录下来的权限：

```bash
git ls-files -s deploy/toolforge/     # 应该是 100755，不是 100644
```

### `找不到仓库：/data/project/<tool>/Vocawiki-bots`

脚本找不到代码。要么没 clone，要么 clone 到了个人 home：

```bash
ls ~/Vocawiki-bots/bots/vocaloid_collection_contributions.py
git clone https://github.com/TimeRen/Vocawiki-bots.git ~/Vocawiki-bots
```

### `找不到 venv：/data/project/<tool>/pyvenv/bin/python`

重跑第 4 步的 `bootstrap-venv`。

### `bad interpreter: No such file or directory`

脚本带了 Windows 的 CRLF。仓库里 `.gitattributes` 已经强制 `*.sh` 用 LF，
但如果是在 Windows 上改完再拷上去的，在服务器上修一下：

```bash
sed -i 's/\r$//' deploy/toolforge/*.sh
```

### `No module named 'pywikibot'`

venv 没建好或没被复用。job 里用的是 `$HOME/pyvenv/bin/python`，
重跑第 4 步的 `bootstrap-venv` 即可。

## UTAU 榜单后处理（bots/utau_chart）

`bots/utau_chart/` 是本机工具 `Vocawiki-create-tool` 识别链路里**纯后处理那一段**的移植：
把 create-tool 已经产出的 chart cache（`{"rows": [...]}`，行是英文键、权重在
`other.评论权重` 里）过一遍

1. **曲名清洗** `clean_song_title()`：固定点、幂等；`【…】` / 整句引号 / `～カバー～` /
   `A配布／B（カバー）`、`A：オリジナル曲：B`、`A「B」`、`Aが「B」歌ってもらった`、
   `B『C』`、`A(…) - B` 等 #64 点名的句式都取到曲名；`LEVEL5-Judgelight-` /
   `Double-Action SWORD-FORM` 这种连字符两侧没空格的曲名不会被切坏；
2. **数字 / 权重求解**：`得点 = 再生 + 评论×评论权重 + 收藏×收藏权重`，由得点反解评论权重
   的可行区间（±1 分覆盖截断与四舍五入）；印刷值在区间内保留，落在区间外（例如模型照抄
   提示词示例 `0.94` 的 #64 事故）按公式纠正；**正确的行不会因为权重印错被清空**；
3. **整页表结构校验**：列串位（得点空、再生有值）、名次撞号、共用同一组数字、得点随名次
   递减 —— 按卡片读数裁决；
4. **收尾审计**：单调性 / 共用数字组 / TOPIC·PICKUP 缺名次 / 等式无解 / 翻唱漏标
   （标题里写着「歌ってみた」却没标「翻唱」），问题写进每行的「备注」并汇总进报告。

它**只读写文件，不写维基、不联网**；输出的是修正后的行，后续还是走本机 create-tool 的
人工核对 / 生成条目。

### 命令行长什么样

```bash
# 单份 cache：修正后的行写到 fixed.json，报告写到 report.json
python -m bots.utau_chart \
  --input  utau-64.json \
  --out    utau-64.fixed.json \
  --report utau-64.report.json

# 有整页排名表时一起给（表行用中文内部键；{名次: {...}} 或 {"table": {...}}）
python -m bots.utau_chart --input utau-64.json --table table-64.json \
  --out utau-64.fixed.json --report utau-64.report.json

# 只看报告摘要，不写文件
python -m bots.utau_chart --input utau-64.json --dry-run
```

`--rule` 默认 `2008`（#64 这一期用 2008 规则；2023 规则的行会给 `得点 = 再生 +
评论×评论权重 + (收藏+点赞)×收藏权重` 的式子）。`--input` 也接受裸行数组与已经清洗过的
中文键行（即 `--out` 的产物，可以反复回灌）；`--table` 的表行一律用中文内部键
（`曲名/得点/再生/评论/收藏/评论权重`，英文键也认）。

报告字段：`rule`、`rows`、`numbered`（有数字的行数）、`consistent`（数字自洽的行数）、
`doubtful`（`[{"title", "why"}]`，数字明确对不上的行）、`cleared`（审计时清掉的共用数字
行数）、`title_changes`（`[{"before", "after"}]`）、`audit`（`monotonic` / `shared` /
`rankless` / `cover` / `doubtful` / `cleared` 明细）。行里以 `_` 开头的内部键
（`_表名次` 等）不会写进输出。

与 create-tool 版本的差别只有歌姬名表：create-tool 从 `utils/name_converter.py` + 用户词典
建表，这里默认空表（纯后处理不 import 那些模块）。空表时 `AでX`（A 是歌姬）不切、
`[UTAU]歌手名 曲名` 走版式启发式；需要时在代码里调
`bots.utau_chart.text.set_vocalists({"重音テト": "重音Teto", ...})`。

### 在 Toolforge 上跑（一次性 job）

脚本：`deploy/toolforge/run-utau-chart.sh`。输入/输出目录、计分规则都可以用环境变量覆盖：

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `UTAU_CHART_IN` | `$HOME/utau_chart/in` | 输入目录，处理里面的每个 `*.json` |
| `UTAU_CHART_OUT` | `$HOME/utau_chart/out` | 输出目录：`<名>.fixed.json` / `<名>.report.json` |
| `UTAU_CHART_RULE` | `2008` | 传给 CLI `--rule` |

```bash
# 1) 把本机的 cache 传到工具 home（become 之后在自己的机器上 scp，或先在工具账号里建目录）
become vocawiki-contrib
mkdir -p ~/utau_chart/in ~/utau_chart/out
# 本机执行：scp utau-64.json <你的shell用户名>@dev.toolforge.org:/data/project/vocawiki-contrib/utau_chart/in/

# 2) 一次性 job 跑完整目录（job 的工作目录是工具 home，命令里的路径必须带 Vocawiki-bots/）
toolforge jobs run utau-chart --image python3.13 --wait \
  --command "./Vocawiki-bots/deploy/toolforge/run-utau-chart.sh"
cat ~/utau-chart.out
```

脚本会先用 `$HOME/pyvenv/bin/python`（不可执行时退 `python3`），cd 到仓库根后对每个
`*.json` 调 `python -m bots.utau_chart`，最后打印「处理了 N 个文件」。它不读 wikitext、
不登录维基，所以不需要 `user-password.py`，也不需要任何网络权限；纯后处理只用
Python 标准库，老 venv 里没有新依赖也无所谓。跑完把 `~/utau_chart/out/*.fixed.json` 取回
本机，回灌 create-tool 继续人工核对即可。

> 注意：`run-utau-chart.sh` 是新文件，提交时记得带上可执行位
> （`git update-index --chmod=+x deploy/toolforge/run-utau-chart.sh`），否则 job 会报
> `Permission denied`。另外这个 job 不在 `jobs.yaml` 里 —— 它是一次性动作，不是定时任务。

### 为什么还不能全自动生成榜单条目

本模块只覆盖「识别结果出来之后」的修正，**video download / ffmpeg 抽帧 / 本地 OCR /
AI key 这几块都还没有移植**（phase 2 才做），所以 Toolforge 上还不能从一期的 n 站链接
自动跑到「生成条目」：

* niconico 视频下载（HLS/AES、CDN 限流/风控）从 Toolforge 能否跑通尚未实测；
* 抽帧要 `ffmpeg`，OCR 要 `rapidocr` / `onnxruntime` 之类的模型与几十 MB 权重；
* 识别要用 AI key（付费凭据，不能进公开仓库，得由工具主人自己配置）。

所以 Toolforge 这一侧的定位是：**人把本机识别好的 cache 传上来，云端做确定性修正与体检**。
这部分能立刻用起来，也是以后整条链路搬上云的第一块积木。

### 本地跑测试

```bash
python -m unittest discover -s tests -p "test_utau_chart.py" -v
```

测试全部离线（fixture 写在测试文件里，不依赖 create-tool 路径），覆盖 #64 的曲名幂等与
七条句式、向こう 0.94→0.97、ieee 0.93 保留、追忆/忧郁的取整区间、列串位 / 共用数字组 /
单调性、审计与 CLI 端到端。

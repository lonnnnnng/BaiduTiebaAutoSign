# 百度贴吧自动签到Github Action版

## 今日签到状态 

## 使用说明

1. Fork 本仓库，然后点击你的仓库右上角的 Settings，找到 Secrets 这一项，添加一个库秘密变量。其中 `BDUSS` 存放你的 BDUSS。支持同时添加多个帐户，BDUSS 之间用 `#` 隔开即可。

![添加库秘密变量](https://user-images.githubusercontent.com/30728105/165701800-ff57b82c-553d-4ddb-9687-d7be1c99801d.png)
![添加BDUSS](https://user-images.githubusercontent.com/30728105/165701943-d9086ff4-b251-437f-bb64-769f62fa730d.png)

2. 设置好环境变量后点击你的仓库上方的 `Actions` 选项，第一次打开需要点击 `I understand...` 按钮，确认在 Fork 的仓库上启用 GitHub Actions 。

3. 任意发起一次commit，可以参考下图流程修改readme文件。

- 打开`README.md`，点击修改按钮

![修改README](https://user-images.githubusercontent.com/30728105/165702570-e07bdd1d-752e-4d30-9994-af850f84ee32.png)

- 修改任意内容，这里在末尾插入了空格。移动到最下面，点击提交。

![添加空行](https://user-images.githubusercontent.com/30728105/165702845-0c918257-ea11-4a9d-90c1-814054d6a20e.png)

4. 至此自动签到就搭建完毕了，可以再次点击`Actions`查看工作记录，如果有`Baidu Tieba Auto Sign`则说明workflow创建成功了。点击右侧记录可以查看详细签到情况

![查看Action](https://user-images.githubusercontent.com/30728105/165702128-f364cda8-ceec-4b14-a5af-67c34b9de005.png)

## 签到结果与校验

每个贴吧签到后都会做一次校验，避免「接口报成功、实际没签上」：

- 第一层（响应自检）：`error_code == 0` 且响应里带 `user_info`、`user_sign_rank` 不为 0，才算「看起来成功」；缺 `user_info` 或 rank 为 0 直接记为假成功。
- 第二层（复检）：用同样参数再签一次。服务端对「今日已签到」一律返回 `160002`，所以第二次拿到 `160002` 说明第一次确实被记录；仍然返回 `0` 就记成**假成功**。

运行结果直接打印在 Action 日志里（不落任何本地文件）：

- 每个贴吧一行 `[明细]`，包含状态、吧名、fid、首次返回、复检返回和原因；
- 每个用户结束时一行统计：`共 N 个贴吧, 成功 x, 已签 y, 失败 z, 假成功 m, 未确认 k`。

状态含义：`成功` / `已签` / `失败` / `假成功`（报成功但复检证明没生效）/ `未确认`（复检请求本身失败）。

可选环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SIGN_VERIFY` | `1` | 写成 `0` 关闭复检（更快，但查不出假成功） |
| `VERIFY_DELAY` | `1.2` | 复检前的基础等待秒数 |

## 稳定性措施

- **关注列表翻完所有页并按 fid 去重**：每页都会打一行 `第N页：新增 x 个吧，累计 y 个，has_more=z`，方便核对有没有漏吧；某页重试后仍失败会保留已拿到的列表并 `ERROR` 提示「列表可能不完整」。
- **单个吧字段缺失不中断**：缺 fid 或吧名的那一个吧记为失败并跳过，同用户后面的吧照常签。
- **tbs 定期刷新**：每 30 个吧刷新一次；签到返回 `340006` 时刷新 tbs 并重签该吧一次。
- **每个账号独立 Session**：多账号不会串 cookie。
- **异常注解**：Action 里若某个用户存在失败/假成功/未确认，会输出一条 `::warning::` 注解（只在运行页高亮，不改变成功状态）。
 

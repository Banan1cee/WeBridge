# WeBridge PR #3：语音、另存识图、风险治理与好感度

## 现象

微信客户端媒体缓存密钥适配不稳定；旧识图兜底可能读取缓存或截图到错误画面。PR 同时引入本地语音链路和群聊好感度规则。

## 根因与影响

媒体密钥/缓存读取和桌面截图都不是用户明确选定的图片来源，可能触发客户端风险特征或把错误画面送给模型。群聊关系分数若不按账号、群、发送者隔离，会串线影响回复。

## 修法

1. **语音**：保留本地 voxd provider、录音快捷方式和播放设备切换保护。
2. **识图**：图片只接受 FolderAutosave 的显式 UIA“另存”结果或用户复制到“看图”文件夹的文件；禁用媒体密钥读取、缓存解密和桌面截图。另存失败记录 `imageNote`/`_media_fail`，交给模型自然装傻，禁止编造画面。
3. **风险治理**：不在失败时静默成功；说明失败原因和下一步，避免误识别与越权取图。
4. **好感度**：以 `(account, chat, sender)` 为主键，保守识别感谢/辱骂/求饶，更新分数后再做一次拒答抽签；关系称呼与拒答只影响群聊触发，不影响私聊。

## 验证

- `E:\work\projects\SelfEvolvingTrader\.venv\Scripts\python.exe -m py_compile bridge_entry.py conversation.py group_behavior.py affinity.py folder_autosave.py transport-source\\bridge\\receiver_mixin.py verify.py`
- `E:\work\projects\SelfEvolvingTrader\.venv\Scripts\python.exe -m unittest -v test_affinity.py`：6 passed
- 原有回归基线：97 passed，2 skipped；本轮聚焦回归另有 `test_group_behavior.py` 等，唯一环境性失败是缺少 `psutil`，与本次改动无关。
- .NET 10 voice worker：0 warnings，0 errors。

## 回滚

回滚本次提交即可恢复前一版；不删除用户配置、会话或媒体文件。

## 发布交接块

- PR：#3
- 四项：local voice / saved-image-only vision / risk governance / group affinity
- 重点核对：图片路径不得调用 `download_image`、媒体密钥兼容层或 `image_ui_fallback`；失败必须有日志和装傻回复。

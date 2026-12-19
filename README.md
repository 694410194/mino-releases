# Mino 安装包

桌面源码由 694410194/mino-agent 的 master 提供。先在 694410194/mino-build 运行 agent-build，指定源码与插件主线完整提交号并选中 packages。检查主线提交核验、Linux 回归、Windows x64 和 macOS arm64 的实际结果。

在本仓 main 运行 Desktop delivery，填写同一次成功构建的编号和不含 v 的版本号。默认只验包。核对构建仓、工作流、版本、源码与插件提交、两份压缩包的 SHA-256、各文件的 SHA-512、更新清单及官网所需文件名。构建产物过期后须重新构建。

取得发版授权后再选 publish。已有草稿、发行或同名标签会阻止上传。两端共同进入一个新草稿，回读所有资产摘要后才公开，再按平台调用 cos-publish。cos-push-test 会真实写入分发环境，只在获批后执行。

本仓还承载服务端 svc-* 和 nginx 发行，桌面流程只创建 v<版本号>。

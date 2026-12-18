LICReportPublisher.exe - 运行要求
================================

必需安装
--------
1. Windows：此程序是 Windows 可执行文件。
2. 首次生成报告前，需要在 Azure DevOps 中创建一个组织范围的个人访问令牌（PAT），
   仅授予 Work Items (Read) 权限，并设置符合公司要求的有效期。
   第一次运行时，程序会安全地要求输入 PAT；在 Azure DevOps 接受后，会将其保存到
   当前 Windows 用户的 Credential Manager，不会写入源码或报告文件。

账号和网络要求
--------------
• PAT 所属账号需要对 AspenTech Azure DevOps 项目拥有 Work Items 读取权限。
• 需要能够连接 Azure DevOps（dev.azure.com）。请遵循组织的代理和网络策略。
• 将 EXE 放在可写入的文件夹中。生成的 HTML 报告保存在 EXE 所在文件夹。

凭据管理
--------
PAT 只保存在当前 Windows 用户的 Credential Manager 中。若 PAT 过期、撤销或需要
更换，请在“控制面板 > 凭据管理器 > Windows 凭据”中删除名为
LICTestingReportPublisher/AzureDevOps/aspentechnology 的通用凭据，然后重新运行
程序并输入新的 PAT。不要将 PAT 分享给他人或放入源码。

无需另外安装
------------
不需要单独安装 Python、Git、Node.js 或 Azure DevOps 命令行工具；程序运行所需的
应用组件已包含在 LICReportPublisher.exe 中。

局域网发布（可选）
------------------
程序生成报告后会启动本机 HTTP 发布服务，使用 TCP 8765 端口。仅在需要让
局域网内其他设备访问报告时，才需要允许 Windows 防火墙接收该端口的连接；
防火墙规则应限制为本地子网，并遵循公司 IT 政策。

发布服务没有登录验证，且使用 HTTP。请仅在可信的局域网中使用，不要将端口
暴露到互联网。若防火墙阻止访问，报告仍会保存在 EXE 所在文件夹中，可在本机
打开 HTML 文件。

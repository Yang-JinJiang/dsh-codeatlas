# 给 agent 的用法

这个仓库是代码链路工具。用户要理解或修改**另一个项目**时，按这个顺序，不要从那个项目的入口文件开始通读。

1. `python -m codeatlas onboard <仓库>`  
   先读导读：一条推荐链路、入口、谁在写表、哪里没解析。
2. `python -m codeatlas doctor <仓库>`  
   看有没有控制器直接打到 Mapper，以及哪些接口没有任何页面或低代码调用。
3. `python -m codeatlas trace <仓库> --target "<接口或类名>"`  
   把导读里的那条链路追完，每步都有 file:line。
4. 改代码之前 `python -m codeatlas snapshot <仓库> --label before`  
   改完 `python -m codeatlas change <仓库> --base-snapshot before`  
   高风险项要逐条回应。分层破坏、绕过中间层、新增写表不能只写“已知悉”。

给人看的交互图在 `<仓库>/.codeatlas/index.html`。agent 自己用命令或 MCP 工具 `codeatlas_onboard`、`codeatlas_doctor`、`codeatlas_trace`、`codeatlas_change`。

更细的判断写在 `skills/codeatlas/SKILL.md`。

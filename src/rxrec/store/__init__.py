"""本地持久化：双状态机、幂等批次台账、原文留底库。

三样都是 SQLite 或纯内存状态，不联网、不依赖服务端：

* :mod:`rxrec.store.state` —— finding 四态与复核单六态的状态机与审计；
* :mod:`rxrec.store.batches` —— 幂等键与批次台账（同批重放不产生第二份单）；
* :mod:`rxrec.store.origins` —— 原文留底（SHA-256 键 + TTL 惰性清理）。

模块按需导入；本文件只声明包边界，避免循环 import。
"""

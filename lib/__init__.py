# 全项目共享库。刻意不做任何 eager import（避免 rag_system/__init__.py 的教训：
# 顶层 import 会让所有消费者被最重的依赖绑架）。

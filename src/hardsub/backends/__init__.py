"""后端层：可插拔的 OCR / ASR / 翻译 / 擦除 / 烧录实现。

约定：
- 每个后端只实现 Protocol，不 import stages；
- 通过 registry 注册，配置里写名字切换；
- 重量级依赖在 ``available()`` 里延迟 import，缺包时给出可执行的安装提示。
"""

# -*- coding: utf-8 -*-
"""网络小工具:统一的客户端标识 UA。

格式:botcabin/<版本> (+<平台>) —— 如实标识本程序(品牌 BotCabin),不伪装成浏览器。
若商店侧 Cloudflare 的浏览器完整性检查(BIC,错误 1010)拦截此 UA,
根治方案是商店侧对 /api/ /bridge/ /endpoint/ 路径关闭 BIC(一行 WAF 规则,
见部署任务卡),本文件随之简化。
"""
import sys

USER_AGENT = "botcabin/0.9.33 (+%s; python %s)" % (
    sys.platform, sys.version.split()[0])

# Third-Party Notices / 第三方组件声明

本项目分发中包含或依赖以下第三方组件:

## workbuddy2api(vendor/workbuddy2api-src, 不入 git 仓库)

- 来源: https://github.com/…/workbuddy2api(Mayer)
- 许可证: MIT License, Copyright (c) 2026 Mayer
- 用途: 可选的账号池/网关能力参考与 openai-compat 驱动对照; 运行时不强制依赖。
- 完整许可文本见 `vendor/workbuddy2api-src/workbuddy2api-main/LICENSE`。

## Python 依赖

- `websockets`(MIT/BSD, 见 PyPI 元数据)——发布包 requirements.txt 固定 12.0。
- `Pillow`(HPND, 可选)——仅在安装时启用 Trae 旧版头像菜单签到的像素定位层。

## 前端构建依赖(console/src)

- Vue 3(MIT)、Vue Router(MIT)、Element Plus(MIT)、Tailwind CSS(MIT)、
  Vite(MIT)——以构建产物形式分发, 许可证允许。

## 厂商名称与标识

落地页使用 WorkBuddy、Trae CN、CodeBuddy、Qoder、豆包等名称和标识，
仅用于说明兼容/可接入的执行体。相关商标和标识归其所有者所有，不表示任何
厂商对本项目的背书或隶属关系。

## 说明

本项目不捆绑 WorkBuddy / Trae / CodeBuddy / Qoder / 豆包 等任何厂商的
客户端二进制或运行时代码；相关商标归其所有者所有，本项目为非官方社区项目。

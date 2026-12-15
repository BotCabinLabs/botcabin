// 品牌单一来源(前端镜像): 真源在 scripts/brand.py, 经 /api/brand 下发。
// 此处的默认值仅作首屏兜底(接口未返回前), 定名后无需改这里。
import { reactive } from 'vue'

export const brand = reactive({
  id: 'botcabin',
  name: 'BotCabin',
  name_zh: 'BotCabin',
  tagline: '你的 AI 机组，都在这一舱',
  tagline_en: 'Your AI crew, one cabin.',
  version: '',
  loaded: false
})

export async function loadBrand() {
  try {
    const r = await fetch('/api/brand', { cache: 'no-store' })
    const j = await r.json()
    if (j && j.ok && j.name) {
      brand.id = j.id || brand.id
      brand.name = j.name
      brand.name_zh = j.name_zh || brand.name_zh
      brand.tagline = j.tagline || brand.tagline
      brand.tagline_en = j.tagline_en || brand.tagline_en
      brand.version = j.version || ''
      brand.loaded = true
    }
  } catch (e) {
    // 接口不可用: 保持兜底显示名
  }
  return brand
}

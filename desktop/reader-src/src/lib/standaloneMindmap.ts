import {Markmap} from 'markmap-view'
export async function renderMindmap(data: Parameters<Markmap['setData']>[0]) {
  const mm = Markmap.create(document.getElementById('mindmap') as unknown as SVGElement)
  await mm.setData(data)
  await document.fonts.ready
  mm.fit()
}

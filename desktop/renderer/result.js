'use strict';
const content = document.getElementById('content'), notice = document.getElementById('notice');
const openError = document.getElementById('open-error');
let resultVersion = 0;

function renderInline(node, text) {
  const parts = String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  for (const part of parts) {
    if (part.startsWith('**') && part.endsWith('**')) {
      const strong = document.createElement('strong'); strong.textContent = part.slice(2, -2); node.append(strong);
    } else if (part.startsWith('`') && part.endsWith('`')) {
      const code = document.createElement('code'); code.textContent = part.slice(1, -1); node.append(code);
    } else node.append(document.createTextNode(part));
  }
}

function render(text) {
  const source = typeof text === 'string' ? text : '';
  content.replaceChildren();
  const preview = source.replace(/!\[[^\]\n]*\]\([^\n]*\)/g, '')
    .replace(/\[([^\]\n]+)\]\([^\n)]*\)/g, '$1')
    .replace(/^\s*\|.*(?:\r?\n|$)/gm, '').trim();
  const excerpt = preview.length <= 680 ? preview : `${preview.slice(0, 680).trimEnd()}…`;
  let list = null, listType = '', code = null;
  for (const line of excerpt.split(/\r?\n/)) {
    if (/^\s*```/.test(line)) {
      if (code) { content.append(code); code = null; } else code = document.createElement('pre');
      list = null; listType = ''; continue;
    }
    if (code) { code.textContent += line + '\n'; continue; }
    if (!line.trim()) { list = null; listType = ''; continue; }
    let match = line.match(/^\s*(#{1,4})\s+(.+)$/);
    if (match) {
      const heading = document.createElement('h' + match[1].length); renderInline(heading, match[2]); content.append(heading);
      list = null; listType = ''; continue;
    }
    match = line.match(/^\s*(?:(\d+)[.)]|([-*+]))\s+(.+)$/);
    if (match) {
      const type = match[1] ? 'ol' : 'ul';
      if (!list || listType !== type) {
        list = document.createElement(type); listType = type;
        if (type === 'ol') list.start = Number(match[1]);
        content.append(list);
      }
      const item = document.createElement('li');
      if (type === 'ol') item.value = Number(match[1]);
      renderInline(item, match[3]); list.append(item); continue;
    }
    const p = document.createElement('p'); renderInline(p, line); content.append(p); list = null; listType = '';
  }
  if (code) content.append(code);
}
function resizeToContent() {
  const h = document.querySelector('header').offsetHeight + document.querySelector('footer').offsetHeight + content.offsetHeight + (notice.hidden ? 0 : notice.offsetHeight + 12) + 22;
  window.resultPopup.resize(h).catch(() => {});
}
window.resultPopup.onResult(result => {
  resultVersion += 1;
  openError.hidden = true;
  document.getElementById('title').textContent = result.state === 'available' && !result.partial ? '成果' : '部分成果';
  notice.hidden = result.state === 'available' && !result.partial && !result.gaps?.length;
  notice.textContent = notice.hidden ? '' : (result.gaps || []).map(x => x.description).filter(Boolean).join('；') || '这份答复还有待确认的部分。';
  render(result.markdown); document.querySelector('main').scrollTop = 0;
  requestAnimationFrame(resizeToContent);
});
document.getElementById('close').addEventListener('click', () => window.resultPopup.action('close'));
const fullButton = document.getElementById('full');
const askButton = document.getElementById('ask');
let openingFull = false;
async function openInWorkbench(action) {
  if (openingFull) return;
  openingFull = true;
  fullButton.disabled = askButton.disabled = true;
  openError.hidden = true;
  const openedVersion = resultVersion;
  try {
    await window.resultPopup.action(action);
  } catch (_) {
    if (openedVersion === resultVersion) {
      openError.textContent = '打开成果失败，请重试。';
      openError.hidden = false;
      requestAnimationFrame(resizeToContent);
    }
  } finally {
    openingFull = false;
    fullButton.disabled = askButton.disabled = false;
  }
}
fullButton.addEventListener('click', () => openInWorkbench('open_full'));
askButton.addEventListener('click', () => openInWorkbench('ask'));



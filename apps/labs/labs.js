const byId = id => document.getElementById(id);
const demo = JSON.parse(byId('demo-data').textContent);
const stages = ['原文件', '导入后', '模板修正'];
const fieldNames = { description: '描述', amount: '金额', event_date: '日期' };
let current = demo.rows.findIndex(row => row.stages[0].order_id === '00125');
let stage = 2;

function valueText(value, source) {
  if (value === null) return source ? '未加引号的空字段' : '空值';
  if (value === '') return source ? '""' : '空字符串';
  return String(value);
}

function note(row, orderId) {
  if (orderId === '00125') {
    return [
      '原文件第 4 行的金额和日期无法转换。',
      '金额和日期转为空值。原文件保留原值。',
      '模板把金额修正为 0.25，日期修正为 2026-11-03。',
    ][stage];
  }
  if (orderId === '00124') {
    return stage === 0 ? '描述字段未加引号，分隔符之间没有字符。' : '描述保持为空值。';
  }
  if (orderId === '00126') {
    return stage === 0 ? '描述字段由两个双引号组成，金额有 20 位整数。' : '描述保持为空字符串，金额保留全部精度。';
  }
  return `订单号保留为文本，可与 CSV 第 ${row.line} 行对照。`;
}

function button(label, action) {
  const control = document.createElement('button');
  control.type = 'button';
  control.textContent = label;
  control.addEventListener('click', action);
  return control;
}

const stageGroups = ['hero-stages', 'work-stages'].map(byId);
for (const group of stageGroups) {
  for (const [index, label] of stages.entries()) {
    group.append(button(label, () => selectStage(index)));
  }
}

for (const key of demo.columns) {
  const heading = document.createElement('th');
  heading.scope = 'col';
  heading.textContent = key;
  byId('column-headings').append(heading);
}

const rows = demo.rows.map((row, index) => {
  const tr = document.createElement('tr');
  const heading = document.createElement('th');
  heading.scope = 'row';
  const select = button(row.stages[0].order_id, () => {
    current = index;
    render();
  });
  heading.append(select);
  tr.append(heading);
  const values = demo.columns.slice(1).map(() => tr.insertCell());
  byId('orders').append(tr);
  return { tr, select, values };
});

function render() {
  const row = demo.rows[current];
  const values = row.stages[stage];
  const id = values.order_id;
  const fields = ['00124', '00126'].includes(id) ? ['description', 'amount'] : ['amount', 'event_date'];
  byId('order-number').textContent = id;
  byId('paper-stage').textContent = stages[stage];
  byId('paper-line').textContent = `原文件第 ${row.line} 行`;
  for (const [index, suffix] of ['one', 'two'].entries()) {
    const field = fields[index];
    byId('paper-label-' + suffix).textContent = fieldNames[field];
    byId('paper-value-' + suffix).textContent = valueText(values[field], stage === 0);
  }
  byId('stage-note').textContent = note(row, id);
  byId('stage').value = stage;
  byId('stage').setAttribute('aria-valuetext', stages[stage]);
  byId('inspection-row').textContent = `${id} · CSV 第 ${row.line} 行 · ${stages[stage]}`;
  byId('inspection-note').textContent = note(row, id);

  for (const group of stageGroups) {
    [...group.children].forEach((control, index) => control.setAttribute('aria-pressed', String(stage === index)));
  }
  for (const [index, elements] of rows.entries()) {
    elements.tr.setAttribute('aria-current', String(index === current));
    elements.select.setAttribute('aria-pressed', String(index === current));
    const record = demo.rows[index].stages[stage];
    elements.values.forEach((cell, field) => {
      cell.textContent = valueText(record[demo.columns[field + 1]], stage === 0);
    });
  }
}

function selectStage(index) {
  stage = index;
  render();
}

byId('stage').addEventListener('input', event => selectStage(Number(event.target.value)));
byId('open-example').addEventListener('click', () => byId('work-title').focus({ preventScroll: true }));
byId('quality-score').textContent = demo.score;
byId('quality-minimum').textContent = demo.minimumScore;
render();
for (const id of ['scrubber', 'example', 'theme', 'brief']) byId(id).hidden = false;

const systemDark = matchMedia('(prefers-color-scheme: dark)');
const theme = byId('theme');
const root = document.documentElement;
function isDark() {
  return root.dataset.theme ? root.dataset.theme === 'dark' : systemDark.matches;
}

function labelTheme() {
  theme.textContent = isDark() ? '浅色' : '深色';
  theme.setAttribute('aria-label', isDark() ? '切换为浅色外观' : '切换为深色外观');
}

theme.addEventListener('click', () => {
  root.dataset.theme = isDark() ? 'light' : 'dark';
  labelTheme();
});
systemDark.addEventListener('change', labelTheme);
labelTheme();

byId('brief-form').addEventListener('submit', event => {
  event.preventDefault();
  const form = event.currentTarget;
  for (const name of ['task', 'acceptance']) {
    const field = form.elements.namedItem(name);
    if (!field.value.trim()) {
      field.focus();
      byId('brief-status').textContent = '请输入任务与验收条件。';
      return;
    }
  }
  const data = new FormData(form);
  const fields = [
    ['服务类型', 'service'], ['任务与预期结果', 'task'], ['格式、规模与频率', 'format'],
    ['运行环境与期限', 'environment'], ['验收条件', 'acceptance'],
  ];
  const contents = fields.map(([label, key]) => `${label}\n${data.get(key).trim()}`).join('\n\n');
  const url = URL.createObjectURL(new Blob(['HANZIVA Labs 技术需求简报\n\n', contents, '\n'], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'HANZIVA-Labs-brief.txt';
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
  byId('brief-status').textContent = '简报已生成。';
});

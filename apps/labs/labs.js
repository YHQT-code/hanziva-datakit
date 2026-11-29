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

const scatterExample = byId('order-scatter');

function startScatter() {
  if (!scatterExample.open) return;
  scatterExample.removeEventListener('toggle', startScatter);
  const cases = JSON.parse(byId('scatter-data').textContent);
  const filter = byId('scatter-filter');
  const plot = byId('scatter-plot');
  const caption = byId('scatter-caption');
  const table = byId('scatter-points');
  const count = new Intl.NumberFormat('zh-CN');
  const context = plot.getContext('2d');

  function draw() {
    const width = plot.clientWidth;
    const height = plot.clientHeight;
    if (!context || !width || !height) return;
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    plot.width = width * scale;
    plot.height = height * scale;
    context.setTransform(scale, 0, 0, scale, 0, 0);
    const style = getComputedStyle(plot);
    const left = 38;
    const right = width - 18;
    const top = 32;
    const bottom = height - 53;
    const x = value => left + value / 100 * (right - left);
    const y = value => bottom - value / 70 * (bottom - top);

    context.strokeStyle = style.getPropertyValue('--line').trim();
    context.fillStyle = style.getPropertyValue('--muted').trim();
    context.font = '12px system-ui, sans-serif';
    context.textAlign = 'right';
    context.beginPath();
    for (const tick of [0, 20, 40, 60]) {
      context.moveTo(left, y(tick));
      context.lineTo(right, y(tick));
      context.fillText(tick, left - 8, y(tick) + 4);
    }
    context.moveTo(left, top);
    context.lineTo(left, bottom);
    context.stroke();
    context.textAlign = 'center';
    for (const tick of [0, 25, 50, 75, 100]) context.fillText(tick, x(tick), bottom + 19);
    context.fillText('订单件数', (left + right) / 2, height - 12);
    context.textAlign = 'left';
    context.fillText('处理时长（小时）', left, 20);

    context.fillStyle = style.getPropertyValue('--accent').trim();
    context.globalAlpha = 0.65;
    context.beginPath();
    for (const [items, hours] of cases[filter.value].points) {
      context.moveTo(x(items) + 2, y(hours));
      context.arc(x(items), y(hours), 2, 0, 2 * Math.PI);
    }
    context.fill();
  }

  function renderScatter() {
    const { sourceRows, matchedRows, eligibleRows, sampleRows, points } = cases[filter.value];
    const label = filter.selectedOptions[0].textContent;
    caption.textContent = `合成订单共 ${count.format(sourceRows)} 行。${label}订单匹配 ${count.format(matchedRows)} 行，其中 ${count.format(eligibleRows)} 对值可绘制，图中显示 ${count.format(sampleRows)} 个样点。`;
    table.replaceChildren(...points.slice(0, 8).map(pair => {
      const row = document.createElement('tr');
      for (const value of pair) row.insertCell().textContent = String(value);
      return row;
    }));
    draw();
  }

  byId('scatter-control').hidden = false;
  byId('scatter-table').hidden = false;
  plot.hidden = !context;
  filter.addEventListener('change', renderScatter);
  theme.addEventListener('click', draw);
  systemDark.addEventListener('change', draw);
  if (context) new ResizeObserver(draw).observe(plot);
  renderScatter();
}

scatterExample.addEventListener('toggle', startScatter);
startScatter();

const brief = byId('brief');
const briefForm = byId('brief-form');
const briefStatus = byId('brief-status');
const briefSource = byId('brief-source');
const briefCompose = byId('brief-compose');
const contact = byId('technical-contact');
const briefFilename = 'HANZIVA-Labs-brief.txt';
// Some mail clients limit launcher URLs. Keep long briefs intact in a file.
const maxMailtoLength = 1900;
briefCompose.hidden = !contact;
const briefCases = new Map([
  ['support', '技术服务'],
  ['workbench', '七行订单核对'],
  ['monthly-reconciliation', '每月对账示例'],
]);
let briefCase = 'support';

for (const entry of document.querySelectorAll('[data-brief-service][data-brief-case]')) {
  entry.hidden = false;
  entry.addEventListener('click', () => {
    briefCase = entry.dataset.briefCase;
    briefSource.textContent = `来源 · ${briefCases.get(briefCase)}`;
    briefForm.elements.namedItem('service').value = entry.dataset.briefService;
    briefStatus.textContent = '';
    brief.open = true;
    briefForm.elements.namedItem('task').focus();
  });
}

briefForm.addEventListener('input', () => { briefStatus.textContent = ''; });

function downloadBrief(contents) {
  const url = URL.createObjectURL(new Blob([contents], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = briefFilename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function openBriefDraft(subject, contents, attachmentNote) {
  const recipient = contact.getAttribute('href').split('?')[0];
  const prefix = `${recipient}?subject=${encodeURIComponent(subject)}&body=`;
  const encodeBody = value => encodeURIComponent(value.replace(/\r\n?|\n/g, '\r\n'));
  let url = prefix + encodeBody(contents);
  const useAttachment = url.length > maxMailtoLength;
  if (useAttachment) {
    downloadBrief(contents);
    url = prefix + encodeBody(attachmentNote);
  }
  const link = document.createElement('a');
  link.href = url;
  document.body.append(link);
  link.click();
  link.remove();
  briefStatus.textContent = useAttachment
    ? '完整简报已保存到本机。请在邮件客户端核对收件人，并附上简报后发送。'
    : '请在邮件客户端核对收件人和内容后发送。';
}

briefForm.addEventListener('submit', event => {
  event.preventDefault();
  const form = event.currentTarget;
  for (const name of ['task', 'acceptance']) {
    const field = form.elements.namedItem(name);
    if (!field.value.trim()) {
      field.focus();
      briefStatus.textContent = '请输入任务与验收条件。';
      return;
    }
  }
  const data = new FormData(form);
  const service = form.elements.namedItem('service').selectedOptions[0].textContent;
  const caseName = `${briefCases.get(briefCase)} (#${briefCase})`;
  const version = byId('case-version').textContent.trim();
  const installedVersion = data.get('installed_version').trim();
  const fields = [
    ['服务类型', service],
    ['案例来源', caseName],
    ['案例适用的 DataKit 版本', version],
    ['已安装的 DataKit 版本', installedVersion],
    ['任务与预期结果', data.get('task')],
    ['文件格式', data.get('format')],
    ['每批数据量', data.get('volume')],
    ['处理频率', data.get('frequency')],
    ['运行环境', data.get('environment')],
    ['期望期限', data.get('deadline')],
    ['验收条件', data.get('acceptance')],
  ];
  const populated = fields.filter(([, value]) => value.trim())
    .map(([label, value]) => `${label}\n${value.trim()}`).join('\n\n');
  const contents = `HANZIVA Labs 技术需求简报\n\n${populated}\n`;
  if (event.submitter === briefCompose && contact) {
    const installed = installedVersion ? `\n\n已安装的 DataKit 版本\n${installedVersion}` : '';
    const attachmentNote = `案例来源\n${caseName}\n\n案例适用的 DataKit 版本\n${version}${installed}\n\n详细需求见附件 ${briefFilename}。\n`;
    openBriefDraft(`HANZIVA Labs DataKit · ${service}`, contents, attachmentNote);
    return;
  }
  downloadBrief(contents);
  briefStatus.textContent = '简报已生成。';
});

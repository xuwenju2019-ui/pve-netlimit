'use strict';

const table = document.querySelector('#nics');
const notice = document.querySelector('#notice');
const refresh = document.querySelector('#refresh');
let busy = false;

function message(text, error = false) {
    notice.textContent = text;
    notice.dataset.error = String(error);
}

async function request(data) {
    const response = await fetch('/api/nics', data ? {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data),
    } : {});
    const result = await response.json();
    if (!response.ok || result.error) {
        throw new Error(result.request_error || result.error || '无法读取网卡配置');
    }
    return result.rows;
}

function textElement(tag, text) {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
}

function rateInput(cell, title, rate, locked) {
    const label = textElement('label', '');
    label.className = 'rate';
    const input = document.createElement('input');
    input.type = 'number';
    input.min = 1;
    input.max = 100000;
    input.step = 1;
    input.placeholder = '不限速';
    input.value = rate ?? '';
    input.disabled = locked;
    input.setAttribute('aria-label', title);
    label.append(input, 'Mbps');
    cell.append(label);
    return input;
}

function render(rows) {
    table.replaceChildren();
    if (!rows.length) {
        table.insertRow().insertCell().textContent = '本节点没有可列出的 QEMU 虚拟网卡。';
    }
    for (const nic of rows) {
        const row = table.insertRow();
        row.insertCell().append(textElement('strong', nic.name || 'VM ' + nic.vmid),
            textElement('small', 'VM ' + nic.vmid));
        row.insertCell().append(textElement('strong', nic.nic),
            textElement('small', nic.bridge || '无网桥'));
        const locked = !nic.supported || nic.native || nic.status === '规则冲突';
        const label = nic.vmid + ' ' + nic.nic;
        const upload = rateInput(row.insertCell(), label + ' 上传限额', nic.upload, locked);
        const download = rateInput(row.insertCell(), label + ' 下载限额', nic.download, locked);
        const state = row.insertCell();
        const stateText = textElement('strong', nic.status);
        stateText.dataset.status = nic.status;
        state.append(stateText);
        if (nic.detail) state.append(textElement('small', nic.detail));
        const save = textElement('button', '保存');
        save.type = 'button';
        save.disabled = locked;
        save.addEventListener('click', () => {
            if (!upload.reportValidity() || !download.reportValidity()) return;
            update({key: nic.key, mac: nic.mac, limits: {
                upload: upload.value === '' ? null : upload.valueAsNumber,
                download: download.value === '' ? null : download.valueAsNumber,
            }}, row, save);
        });
        row.insertCell().append(save);
    }
}

async function update(data, row, save) {
    if (busy) return;
    busy = true;
    refresh.disabled = true;
    if (save) save.disabled = true;
    message(data ? '正在保存限速…' : '正在读取网卡…');
    try {
        const rows = await request(data);
        if (!data) {
            render(rows);
            message('已刷新 ' + rows.length + ' 张网卡');
        } else {
            const saved = rows.find(nic => nic.key === data.key);
            if (saved) {
                const state = row.cells[4];
                const stateText = textElement('strong', saved.status);
                stateText.dataset.status = saved.status;
                state.replaceChildren(stateText);
                if (saved.detail) state.append(textElement('small', saved.detail));
            }
            const failed = !saved || ['应用失败', '规则冲突'].includes(saved.status);
            message(saved ? '配置已保存 · ' + saved.status : '已保存，网卡清单有变化，请刷新', failed);
        }
    } catch (error) {
        message(error.message, true);
    } finally {
        busy = false;
        refresh.disabled = false;
        if (save) save.disabled = false;
    }
}

refresh.addEventListener('click', () => update());
update();

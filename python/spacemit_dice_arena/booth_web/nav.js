// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
(() => {
  const link = document.createElement('a');
  link.id = 'back-booth';
  link.href = '/booth/';
  link.textContent = '展台工作台';
  const brand = document.querySelector('.topbar > span');
  if (brand) {
    brand.replaceChildren(link, ' / 手眼标定');
    return;
  }
  window.boothNav = true;
  const status = document.querySelector('.companion-status');
  if (!status) return;
  link.style.color = 'inherit';
  status.style.display = 'inline-flex';
  status.replaceChildren(link);
  for (const id of ['speakerSettings', 'micSettings']) {
    const control = document.getElementById(id);
    if (control) control.style.display = 'none';
  }
})();

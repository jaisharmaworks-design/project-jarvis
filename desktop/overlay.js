'use strict';

(() => {
  const root = document.getElementById('overlay-root');
  const cursorAnchor = document.getElementById('cursor-anchor');
  const cursorFill = document.getElementById('cursor-fill');
  const clickRipple = document.getElementById('click-ripple');
  const highlightBox = document.getElementById('highlight-box');
  const statusPill = document.getElementById('status-pill');
  const pillText = document.getElementById('pill-text');

  const TONES = {
    cyan: '#22d3ee',
    amber: '#f59e0b',
    rose: '#f43f5e',
  };

  let rippleTimer = null;
  let highlightTimer = null;

  function normalizeTone(tone) {
    return tone === 'amber' || tone === 'rose' ? tone : 'cyan';
  }

  function applyTone(tone) {
    const safeTone = normalizeTone(tone);
    if (cursorFill) {
      cursorFill.setAttribute('fill', TONES[safeTone]);
    }
    if (statusPill) {
      statusPill.classList.remove('tone-cyan', 'tone-amber', 'tone-rose');
      statusPill.classList.add(`tone-${safeTone}`);
    }
    if (highlightBox) {
      highlightBox.classList.remove('tone-cyan', 'tone-amber', 'tone-rose');
      highlightBox.classList.add(`tone-${safeTone}`);
    }
    if (clickRipple) {
      clickRipple.classList.remove('tone-cyan', 'tone-amber', 'tone-rose');
      clickRipple.classList.add(`tone-${safeTone}`);
    }
  }

  function hideAll() {
    if (rippleTimer) {
      clearTimeout(rippleTimer);
      rippleTimer = null;
    }
    if (highlightTimer) {
      clearTimeout(highlightTimer);
      highlightTimer = null;
    }
    if (root) root.classList.remove('visible');
    if (cursorAnchor) cursorAnchor.classList.remove('visible');
    if (highlightBox) highlightBox.classList.remove('visible');
    if (statusPill) statusPill.classList.remove('visible');
    if (clickRipple) clickRipple.classList.remove('pulse');
  }

  function triggerRipple(isDouble) {
    if (!clickRipple) return;
    if (rippleTimer) {
      clearTimeout(rippleTimer);
      rippleTimer = null;
    }
    clickRipple.classList.remove('pulse');
    void clickRipple.offsetWidth;
    clickRipple.classList.add('pulse');
    if (isDouble) {
      rippleTimer = setTimeout(() => {
        clickRipple.classList.remove('pulse');
        void clickRipple.offsetWidth;
        clickRipple.classList.add('pulse');
      }, 170);
    }
  }

  function handleCursorCmd(payload) {
    if (!payload || typeof payload !== 'object') return;
    const cmd = payload.cmd || 'move';
    if (cmd === 'hide' || cmd === 'abort') {
      hideAll();
      return;
    }

    applyTone(payload.tone);
    if (root) root.classList.add('visible');

    if (Number.isFinite(payload.dipX) && Number.isFinite(payload.dipY) && cursorAnchor) {
      const x = Math.round(payload.dipX);
      const y = Math.round(payload.dipY);
      cursorAnchor.classList.toggle('instant', Boolean(payload.instant));
      cursorAnchor.classList.toggle('drawing', cmd === 'drag' || cmd === 'draw');
      cursorAnchor.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      cursorAnchor.classList.add('visible');
    }

    if (payload.rect && typeof payload.rect === 'object' && highlightBox) {
      const left = Math.round(Number(payload.rect.left || 0));
      const top = Math.round(Number(payload.rect.top || 0));
      const width = Math.max(8, Math.round(Number(payload.rect.width || 0)));
      const height = Math.max(8, Math.round(Number(payload.rect.height || 0)));
      highlightBox.style.width = `${width}px`;
      highlightBox.style.height = `${height}px`;
      highlightBox.style.transform = `translate3d(${left}px, ${top}px, 0)`;
      highlightBox.classList.add('visible');
      if (highlightTimer) clearTimeout(highlightTimer);
      if (cmd !== 'highlight') {
        highlightTimer = setTimeout(() => {
          highlightBox.classList.remove('visible');
        }, 1600);
      }
    } else if (cmd !== 'highlight' && highlightBox) {
      highlightBox.classList.remove('visible');
    }

    if (typeof payload.text === 'string' && payload.text.trim()) {
      if (pillText) pillText.textContent = payload.text.trim();
      if (statusPill) statusPill.classList.add('visible');
    } else if (cmd !== 'pill' && statusPill) {
      statusPill.classList.remove('visible');
    }

    if (cmd === 'click') {
      triggerRipple(payload.button === 'double');
    }
  }

  window.jarvisOverlay?.onCursorCmd?.(handleCursorCmd);
})();

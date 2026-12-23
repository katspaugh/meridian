(() => {
  'use strict';

  const reducedMotionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  let prefersReducedMotion = reducedMotionQuery.matches;
  const liveStatus = document.getElementById('live-status');

  function announce(message) {
    if (!liveStatus) return;
    liveStatus.textContent = '';
    requestAnimationFrame(() => {
      liveStatus.textContent = message;
    });
  }

  /* ------------------------------------------------------------------------
     1. Mobile Navigation Drawer (with desktop breakpoint auto-close)
     ------------------------------------------------------------------------ */
  const navToggle = document.querySelector('.nav-toggle');
  const mobileMenu = document.getElementById('mobile-menu');
  const desktopQuery = window.matchMedia('(min-width: 921px)');

  function closeMobileMenu() {
    if (!navToggle || !mobileMenu) return;
    navToggle.setAttribute('aria-expanded', 'false');
    mobileMenu.hidden = true;
  }

  if (navToggle && mobileMenu) {
    navToggle.addEventListener('click', () => {
      const open = navToggle.getAttribute('aria-expanded') === 'true';
      navToggle.setAttribute('aria-expanded', String(!open));
      mobileMenu.hidden = open;
    });

    mobileMenu.querySelectorAll('a').forEach((link) => {
      link.addEventListener('click', closeMobileMenu);
    });

    document.querySelectorAll('.nav .brand, .nav-actions a').forEach((link) => {
      link.addEventListener('click', closeMobileMenu);
    });

    const onViewportChange = (e) => {
      if (e.matches) closeMobileMenu();
    };
    if (desktopQuery.addEventListener) {
      desktopQuery.addEventListener('change', onViewportChange);
    } else if (desktopQuery.addListener) {
      desktopQuery.addListener(onViewportChange);
    }
  }

  /* ------------------------------------------------------------------------
     2. Copy-to-Clipboard Buttons
     ------------------------------------------------------------------------ */
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch {
        // Fall through to execCommand fallback if Clipboard API permission is unavailable.
      }
    }
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = Boolean(document.execCommand && document.execCommand('copy'));
    } finally {
      document.body.removeChild(area);
    }
    if (!ok) {
      throw new Error('Copy command failed');
    }
  }

  document.querySelectorAll('[data-copy-target]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const targetId = btn.getAttribute('data-copy-target');
      const source = targetId ? document.getElementById(targetId) : null;
      if (!source) return;
      const text = source.textContent.trim();
      const label = btn.querySelector('.copy-label');
      clearTimeout(btn._copyTimer);
      try {
        await copyText(text);
        btn.classList.remove('is-failed');
        btn.classList.add('is-copied');
        if (label) label.textContent = 'Copied';
        announce('Copied command to clipboard.');
        btn._copyTimer = setTimeout(() => {
          btn.classList.remove('is-copied');
          if (label) label.textContent = 'Copy';
        }, 1800);
      } catch {
        btn.classList.remove('is-copied');
        btn.classList.add('is-failed');
        if (label) label.textContent = 'Failed';
        announce('Could not copy automatically. Select the command text to copy.');
        btn._copyTimer = setTimeout(() => {
          btn.classList.remove('is-failed');
          if (label) label.textContent = 'Copy';
        }, 2200);
      }
    });
  });

  /* ------------------------------------------------------------------------
     3. Interactive Workflow Graph Node Inspector
     ------------------------------------------------------------------------ */
  const WF_NODES = {
    intake: {
      kicker: 'INTAKE · ⌘N',
      title: 'New Workstream',
      desc: 'Start an independent task in a Git repo or local folder. In Git repos, Meridian creates a fresh meridian/<id> branch from origin’s latest default branch (starting at the checkout’s current commit without an origin remote, or the last fetched default branch if origin can’t be reached). On APFS, ignored dependency and build folders are copy-on-write cloned (rewriting internal links into the worktree where possible) when the containing folder exists in the worktree and nothing is there yet (preserving populated destinations and skipping anything Git would show), while .env and .env.* files stay shared symlinks. Without cloning (non-APFS, another volume, symlinked node_modules, or when a clone would still lead into the checkout), node_modules falls back to a shared symlink and other build folders are omitted. Non-Git folders are edited in place.',
      metrics: [
        ['Workstreams (example 30d)', '11'],
        ['Default branch fetch', 'Automatic'],
        ['Deps & build (APFS)', 'Cloned / fallback'],
        ['Agents supported', '4 CLIs + shell'],
      ],
      note: 'Press + beside the terminal tabs when you want a second agent or plain shell sharing the exact same worktree.',
    },
    scout: {
      kicker: 'BOT · SCHEDULED',
      title: 'Scout',
      desc: 'Polls linked GitHub PRs, notifications, and Linear issues. Routes actionable comments, replies, and merge conflicts directly to the matching workstream once its agent is idle.',
      metrics: [
        ['Streams opened (example)', '3'],
        ['Comments routed (example)', '4'],
        ['Linear question poll', '~45 sec'],
        ['Conflict handoffs', 'Automatic'],
      ],
      note: 'Can reopen a completed stream and restart an offline agent when new actionable feedback arrives.',
    },
    buddy: {
      kicker: 'BOT · GITHUB PR REVIEWS',
      title: 'Review buddy',
      desc: 'Watches direct GitHub review requests addressed to you and opens an isolated Claude workstream at the PR head to draft inline review comments.',
      metrics: [
        ['Direct requests (example 30d)', '3'],
        ['Review mode', 'Comment only'],
        ['Project hooks from PR', 'Skipped'],
        ['Team requests', 'Skipped'],
      ],
      note: 'Review buddy never approves, requests changes, merges, or pushes — it prepares inline review feedback for you.',
    },
    implement: {
      kicker: 'WORK · ISOLATED WORKTREES',
      title: 'Implement',
      desc: 'Coding agents run inside embedded Ghostty terminals backed by dtach sockets and shared Beads subtasks. Large tasks can fan out into up to four parallel sub-workstreams.',
      metrics: [
        ['Handoffs (example 30d)', '18'],
        ['Claude / Codex (example)', '11 · 7'],
        ['Quit resilience', 'dtach'],
        ['Task persistence', 'Beads'],
      ],
      note: 'Agents read Always-on standing rules at session start and with each prompt; agents with hooks receive file/command rules right after a matching tool call and get handoff rules returned once so review starts from the next handoff (Codex and both reviewers read every rule upfront with its scope noted).',
    },
    review: {
      kicker: 'REVIEW NODE',
      title: 'Dual Independent Review',
      desc: 'Runs on completed implementation handoffs (after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff). Fable (Claude) and Codex each receive the captured diff (up to 2 MB), verification evidence, and up to four screenshots in fresh high-effort sessions.',
      metrics: [
        ['Reviews (example 30d)', '18'],
        ['Passed first review', '14 of 18'],
        ['Changes requested', '4'],
        ['Reviewers only comment', 'You merge'],
      ],
      note: 'Both reviewers receive shared Reviewer instructions plus your project’s approved standing rules.',
    },
    merged: {
      kicker: 'DONE · OWNER MERGED',
      title: 'Merged Pull Requests',
      desc: 'Counts pull requests you authored and merged. Manager only surfaces a merge-ready card when CI is green, GitHub reports no conflicts, and the PR head matches the reviewed commit.',
      metrics: [
        ['Merged (example 30d)', '14 PRs'],
        ['Final merge authority', 'Owner only'],
        ['Clean merge signals', 'Fed to Retro'],
        ['Repo footprint', 'Zero files'],
      ],
      note: 'Clean merges that passed by round 2 also feed Retro so practices that worked well can become standing rules.',
    },
    ask: {
      kicker: 'INTAKE · ⌘⇧N',
      title: 'Ask a Question',
      desc: 'Start a read-only question about any repository or folder without creating a worktree branch or modifying files. Ideal for tracing bugs or planning changes before coding.',
      metrics: [
        ['Questions (example 30d)', '5'],
        ['Shortcut', '⌘⇧N'],
        ['Default agent', 'Claude / Codex'],
        ['Branch created', 'None'],
      ],
      note: 'Choose the default agent for questions right from Workflow → Ask a question.',
    },
    researcher: {
      kicker: 'WORK · READ-ONLY',
      title: 'Read-Only Researcher',
      desc: 'Inspects your codebase with read-only tools and your project’s approved standing rules. Answers stay saved so you can revisit them or launch a build straight from the answer.',
      metrics: [
        ['Answered (example)', '5'],
        ['Promoted to build (example)', '3'],
        ['Repository writes', 'None'],
        ['Standing rules loaded', 'Yes'],
      ],
      note: 'Customize Researcher instructions or restore the built-in default anytime.',
    },
    answered: {
      kicker: 'DONE · BUILD THIS',
      title: 'Answered Question',
      desc: 'When an answer identifies the fix, click Build this to open a full implementation workstream seeded with the Researcher’s findings and linked context.',
      metrics: [
        ['Promoted (example 30d)', '3'],
        ['Handoff action', 'Build this'],
        ['New worktree created', 'On click'],
        ['Tracked in Workflow', 'Blue dashed arc'],
      ],
      note: 'Questions that only needed an explanation stay archived cleanly without cluttering your branches.',
    },
    retro: {
      kicker: 'RETRO · WEEKLY / DAILY',
      title: 'Self-Improving Retro Loop',
      desc: 'Reads recent review findings, reviewer disagreements, blockers, and clean merges. When the same pattern shows up in at least two workstreams, Retro proposes a standing rule or instruction diff.',
      metrics: [
        ['Schedule', 'Weekly / Daily'],
        ['Early trigger', 'Repeat rework'],
        ['Evidence threshold', '≥ 2 streams'],
        ['Autonomous edits', 'Never'],
      ],
      note: 'Every proposal shows its rationale and linked reviews. Rejected proposals are never repeated.',
    },
    rules: {
      kicker: 'STANDING RULES',
      title: 'Project Standing Rules',
      desc: 'Approved rules apply Always (agents read them at session start and with each prompt, alongside the Researcher) or only when scoped: agents with hooks read file/command rules right after a matching tool call and get handoff rules returned once so review starts from the next handoff; Codex and both reviewers read every rule upfront with its scope noted — turning repeated review catches into durable team habits.',
      metrics: [
        ['Pending (example)', '2'],
        ['Active rules (example)', '4'],
        ['Stored in', 'Meridian data'],
        ['Written to Git repo', 'Never'],
      ],
      note: 'Review the full rule text or line diff, then click Save, Apply, or No. First-review pass rate tracks impact over time.',
    },
  };

  const wfNodes = Array.from(document.querySelectorAll('[data-wf-node]'));
  const wfKicker = document.getElementById('wf-detail-kicker');
  const wfTitle = document.getElementById('wf-detail-title');
  const wfDesc = document.getElementById('wf-detail-desc');
  const wfMetrics = document.getElementById('wf-detail-metrics');
  const wfNote = document.getElementById('wf-detail-note');

  function selectWorkflowNode(key) {
    const data = WF_NODES[key];
    if (!data) return;
    wfNodes.forEach((n) => n.classList.toggle('is-selected', n.dataset.wfNode === key));
    if (wfKicker) wfKicker.textContent = data.kicker;
    if (wfTitle) wfTitle.textContent = data.title;
    if (wfDesc) wfDesc.textContent = data.desc;
    if (wfNote) wfNote.textContent = data.note;
    if (wfMetrics) {
      wfMetrics.innerHTML = data.metrics
        .map(([label, val]) => `<div><span>${label}</span><strong>${val}</strong></div>`)
        .join('');
    }
  }

  wfNodes.forEach((node) => {
    node.addEventListener('click', () => selectWorkflowNode(node.dataset.wfNode));
    node.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        selectWorkflowNode(node.dataset.wfNode);
      }
    });
  });

  /* ------------------------------------------------------------------------
     5. Interactive Bots Factory Spotlight
     ------------------------------------------------------------------------ */
  const BOTS = {
    manager: {
      badge: 'HOME CHAT · ⇧⌘M',
      title: 'Manager',
      desc: 'Briefs you across every active workstream, surfaces blockers and decisions in the From Manager card, and nudges you to merge only when CI is green, no conflicts exist, and the PR head matches the reviewed commit.',
      sources: ['github', 'linear', 'handoff'],
      lines: [
        '<span class="t-ok">✓</span> PR #421 · checks 6/6 · dual review passed',
        '<span class="t-amber">!</span> Speed up checkout · needs your answer on cache TTL',
        '<span class="t-purple">◆</span> Retro proposed 2 standing rules for review',
      ],
    },
    scout: {
      badge: 'WATCHER · ~5 MIN POLL',
      title: 'Scout',
      desc: 'Watches PR discussions, inline comments, GitHub notifications, Linear threads, and merge conflicts. Routes actionable feedback straight to the right workstream once its agent is idle — and skips acknowledgements.',
      sources: ['github', 'linear'],
      lines: [
        '<span class="t-cyan">→</span> Routed inline comment on PR #421 → meridian/a94c1f',
        '<span class="t-purple">→</span> Linear reply on ENG-412 delivered to idle Codex tab',
        '<span class="t-amber">!</span> Merge conflict detected on PR #415 · rebase brief queued',
      ],
    },
    reviewer: {
      badge: 'AUTOMATIC · FABLE + CODEX',
      title: 'Reviewer',
      desc: 'Captures finished implementation handoffs (after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff) with the diff, verification evidence, and up to four screenshots, then launches fresh high-effort Fable and Codex reviewers in parallel.',
      sources: ['handoff'],
      lines: [
        '<span class="t-ok">✓</span> Fable reviewer · passed (verified line 42 monotonic guard)',
        '<span class="t-ok">✓</span> Codex reviewer · passed (zero scope regressions)',
        '<span class="t-dim">·</span> Local recordings &amp; logs kept on Mac, excluded from review input',
      ],
    },
    buddy: {
      badge: 'GITHUB DIRECT REVIEWS',
      title: 'Review buddy',
      desc: 'Picks up direct GitHub review requests addressed to you and launches an isolated Claude workstream at the PR head to prepare a single comment review with inline feedback.',
      sources: ['github'],
      lines: [
        '<span class="t-amber">→</span> Direct review request on katspaugh/meridian#198',
        '<span class="t-cyan">✓</span> Checked out PR head in isolated worktree (PR hooks skipped)',
        '<span class="t-ok">✓</span> Drafted 3 inline comments · awaiting your permission to post',
      ],
    },
    retro: {
      badge: 'SELF-IMPROVING · WEEKLY / DAILY',
      title: 'Retro',
      desc: 'Reads review findings, reviewer disagreements, blockers, and clean merges across recent workstreams. When a pattern repeats in two or more streams, Retro proposes a concrete standing rule or Reviewer instructions diff.',
      sources: ['handoff'],
      lines: [
        '<span class="t-purple">◆</span> Pattern found across 3 streams: missing unedited test output',
        '<span class="t-ok">+</span> Proposal ready: "Paste unedited test output in every handoff"',
        '<span class="t-dim">·</span> Waiting for your click: [Save] [Apply] [No]',
      ],
    },
    custom: {
      badge: 'ON DEMAND · HOURLY · DAILY · WEEKLY',
      title: 'Custom bots',
      desc: 'Click + beside Bots to create your own scheduled or on-demand bots with a saved prompt and persistent Home Chat. On Claude Code, scheduled runs can even list and spin up new workstreams.',
      sources: ['github', 'linear', 'handoff'],
      lines: [
        '<span class="t-emerald">●</span> Morning triage · Daily 09:00 · scanned 12 open issues',
        '<span class="t-purple">●</span> Flaky test audit · Weekly Mon · opened 1 workstream',
        '<span class="t-dim">·</span> Pause schedule anytime without losing Home Chat history',
      ],
    },
  };

  const botPills = Array.from(document.querySelectorAll('.bot-pill'));
  const factoryBoard = document.querySelector('.factory-board');
  const botSpotlight = document.getElementById('bot-spotlight');
  const sourceCards = Array.from(document.querySelectorAll('.f-card[data-source]'));
  const botBadge = document.getElementById('bot-badge');
  const botTitle = document.getElementById('bot-title');
  const botDesc = document.getElementById('bot-desc');
  const botSnippet = document.getElementById('bot-snippet');

  function activateBot(key, focusTab = false) {
    const bot = BOTS[key];
    if (!bot) return;
    botPills.forEach((pill) => {
      const active = pill.dataset.bot === key;
      pill.classList.toggle('is-active', active);
      pill.setAttribute('aria-selected', String(active));
      if (active && focusTab) pill.focus();
    });
    if (factoryBoard) factoryBoard.dataset.activeBot = key;
    if (botSpotlight) botSpotlight.setAttribute('aria-labelledby', `bot-tab-${key}`);
    if (botBadge) botBadge.textContent = bot.badge;
    if (botTitle) botTitle.textContent = bot.title;
    if (botDesc) botDesc.textContent = bot.desc;
    if (botSnippet) {
      botSnippet.innerHTML = bot.lines.map((l) => `<div class="ht-line">${l}</div>`).join('');
    }
    sourceCards.forEach((card) => {
      card.classList.toggle('is-highlighted', bot.sources.includes(card.dataset.source));
    });
  }

  botPills.forEach((pill, idx) => {
    pill.addEventListener('click', () => activateBot(pill.dataset.bot));
    pill.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const dir = e.key === 'ArrowRight' ? 1 : -1;
        const next = botPills[(idx + dir + botPills.length) % botPills.length];
        activateBot(next.dataset.bot, true);
      }
    });
  });
  activateBot('manager');

  /* ------------------------------------------------------------------------
     6. Workflow Loop 6-Tab Switcher
     ------------------------------------------------------------------------ */
  const loopTabs = Array.from(document.querySelectorAll('.loop-tab'));
  const loopPanels = Array.from(document.querySelectorAll('[data-loop-panel]'));

  function activateLoop(key, focusTab = false) {
    loopTabs.forEach((tab) => {
      const active = tab.dataset.loop === key;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
      if (active && focusTab) tab.focus();
    });
    loopPanels.forEach((panel) => {
      const active = panel.dataset.loopPanel === key;
      panel.classList.toggle('is-active', active);
      panel.hidden = !active;
    });
    syncSvgAnimations();
  }

  loopTabs.forEach((tab, idx) => {
    tab.addEventListener('click', () => activateLoop(tab.dataset.loop));
    tab.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const dir = e.key === 'ArrowRight' ? 1 : -1;
        const next = loopTabs[(idx + dir + loopTabs.length) % loopTabs.length];
        activateLoop(next.dataset.loop, true);
      }
    });
  });

  /* ------------------------------------------------------------------------
     7. Pause Off-Screen & Reduced-Motion Animations (CSS + SVG SMIL)
     ------------------------------------------------------------------------ */
  const animatedStages = Array.from(document.querySelectorAll('[data-animate-stage]'));

  function syncSvgAnimations() {
    animatedStages.forEach((stage) => {
      const stageActive = !prefersReducedMotion && stage.classList.contains('is-visible');
      stage.querySelectorAll('svg').forEach((svg) => {
        if (typeof svg.pauseAnimations !== 'function') return;
        const hiddenAncestor = svg.closest('[hidden]');
        if (stageActive && !hiddenAncestor) {
          svg.unpauseAnimations();
        } else {
          svg.pauseAnimations();
        }
      });
    });
  }

  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          entry.target.classList.toggle('is-visible', entry.isIntersecting);
        });
        syncSvgAnimations();
      },
      { rootMargin: '120px 0px' }
    );
    animatedStages.forEach((el) => io.observe(el));
  } else {
    animatedStages.forEach((el) => el.classList.add('is-visible'));
  }
  syncSvgAnimations();

  /* ------------------------------------------------------------------------
     8. Hero Stippled Meridian-Arc Canvas
     ------------------------------------------------------------------------ */
  const canvas = document.getElementById('meridian-canvas');
  let restartCanvas = () => {};

  if (canvas && canvas.getContext) {
    const ctx = canvas.getContext('2d');
    let width = 0;
    let height = 0;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let points = [];
    let visible = true;
    let rafId = 0;

    function buildPoints() {
      points = [];
      const cx = width * 0.5;
      const cy = height * 0.48;
      const radius = Math.max(width, height) * 0.58;
      const meridians = 15;
      const dotsPerArc = Math.min(95, Math.max(46, Math.floor(width / 16)));

      for (let m = 0; m < meridians; m++) {
        const lon = (m / (meridians - 1) - 0.5) * Math.PI * 1.15;
        for (let i = 0; i < dotsPerArc; i++) {
          const lat = (i / (dotsPerArc - 1) - 0.5) * Math.PI * 0.88;
          const x = cx + Math.sin(lon) * Math.cos(lat) * radius;
          const y = cy + Math.sin(lat) * radius * 0.62;
          const edgeFade = Math.cos(lat) * (1 - Math.abs(lon) / 2.2);
          if (edgeFade <= 0.08) continue;
          const palettePick = (m + i) % 11;
          const color =
            palettePick === 0
              ? 'rgba(52, 211, 153,'
              : palettePick === 4
              ? 'rgba(192, 132, 252,'
              : 'rgba(245, 239, 226,';
          points.push({
            x,
            y,
            phase: m * 0.45 + i * 0.14,
            baseAlpha: Math.min(0.32, edgeFade * 0.28),
            size: palettePick === 0 || palettePick === 4 ? 1.55 : 1.15,
            color,
          });
        }
      }
    }

    function resize() {
      const rect = canvas.getBoundingClientRect();
      width = rect.width;
      height = rect.height;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(width * dpr));
      canvas.height = Math.max(1, Math.floor(height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      buildPoints();
      draw(0);
    }

    function draw(time) {
      ctx.clearRect(0, 0, width, height);
      const t = time * 0.00055;
      for (let i = 0; i < points.length; i++) {
        const p = points[i];
        const wave = prefersReducedMotion ? 0 : Math.sin(t + p.phase);
        const alpha = Math.max(0.03, p.baseAlpha + wave * 0.09);
        const dy = prefersReducedMotion ? 0 : wave * 2.4;
        ctx.fillStyle = `${p.color}${alpha.toFixed(3)})`;
        ctx.fillRect(p.x, p.y + dy, p.size, p.size);
      }
    }

    function tick(time) {
      if (!visible || prefersReducedMotion) return;
      draw(time);
      rafId = requestAnimationFrame(tick);
    }

    restartCanvas = () => {
      cancelAnimationFrame(rafId);
      draw(0);
      if (visible && !prefersReducedMotion) {
        rafId = requestAnimationFrame(tick);
      }
    };

    if ('IntersectionObserver' in window) {
      const heroObserver = new IntersectionObserver((entries) => {
        visible = entries[0].isIntersecting;
        cancelAnimationFrame(rafId);
        if (visible && !prefersReducedMotion) rafId = requestAnimationFrame(tick);
      });
      heroObserver.observe(canvas);
    }

    window.addEventListener('resize', resize, { passive: true });
    resize();
    if (!prefersReducedMotion) rafId = requestAnimationFrame(tick);
  }

  const onReducedMotionChange = (e) => {
    prefersReducedMotion = e.matches;
    syncSvgAnimations();
    restartCanvas();
  };
  if (reducedMotionQuery.addEventListener) {
    reducedMotionQuery.addEventListener('change', onReducedMotionChange);
  } else if (reducedMotionQuery.addListener) {
    reducedMotionQuery.addListener(onReducedMotionChange);
  }
})();

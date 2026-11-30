/* ============================================================
   MERIDIAN — demo crypto trading interface
   No libraries. Charts are SVG drawn by hand.
   Everything here is make-believe: no network, no accounts,
   no real prices, and nothing is ever bought or sold.
   ============================================================ */

(function () {
  "use strict";

  const root = document.documentElement;
  const $ = (s, c = document) => c.querySelector(s);
  const $$ = (s, c = document) => [...c.querySelectorAll(s)];
  const calm = matchMedia("(prefers-reduced-motion: reduce)");

  /* ---------- the fake world ---------- */
  const DEMO = { email: "demo@meridian.app", password: "meridian2026" };

  // `tone` is the coin's own brand colour. The interface itself is
  // near-black and one pale mint; ALL the other colour on the page comes
  // from these discs, which is how the reference does it.
  const ASSETS = [
    {
      sym: "BTC",
      name: "Bitcoin",
      ic: "btc",
      tone: "#f7931a",
      tag: "Highest volume",
      price: 67420.55,
      chg: 2.41,
      held: 0.312,
    },
    {
      sym: "ETH",
      name: "Ethereum",
      ic: "eth",
      tone: "#627eea",
      tag: "Top gainer",
      price: 3284.1,
      chg: 1.18,
      held: 2.94,
    },
    {
      sym: "SOL",
      name: "Solana",
      ic: "sol",
      tone: "#19c8a0",
      tag: "Most traded",
      price: 171.62,
      chg: -0.74,
      held: 18.5,
    },
    {
      sym: "ADA",
      name: "Cardano",
      ic: "ada",
      tone: "#3468d1",
      tag: "New listing",
      price: 0.78,
      chg: 3.06,
      held: 4200.0,
    },
  ];

  const ACCOUNTS = [
    {
      name: "Cash",
      ic: "cash",
      tone: "#7b8496",
      chg: 2.5,
      value: 15860.0,
      on: false,
    },
    {
      name: "Investment",
      ic: "fund",
      tone: "#8f7bd4",
      chg: 12.4,
      value: 10420.0,
      on: false,
    },
    {
      name: "Crypto",
      ic: "crypto",
      tone: "#f7931a",
      chg: 2.31,
      value: 0,
      on: true,
    },
  ];

  // The donut is the one place the interface spends colour, so it borrows
  // the coins' hues rather than inventing four more.
  const BUCKETS = [
    { name: "Crypto", pct: 54, tone: "#9be2a1" },
    { name: "Investment", pct: 28, tone: "#627eea" },
    { name: "Gold", pct: 11, tone: "#f7931a" },
    { name: "Cash", pct: 7, tone: "#4b5567" },
  ];

  const TX = [
    {
      kind: "sell",
      to: "Sent to 0x1e8…d533B",
      when: "Completed · Today 10:42",
      coin: "-3.329 ETH",
      usd: "-9,878.83 USD",
    },
    {
      kind: "buy",
      to: "Received from 0x7a2…91cE",
      when: "Completed · Today 08:05",
      coin: "+0.0180 BTC",
      usd: "+1,213.57 USD",
    },
    {
      kind: "sell",
      to: "Sent to 0xb41…2f80",
      when: "Completed · Yesterday",
      coin: "-54.00 SOL",
      usd: "-9,267.48 USD",
    },
    {
      kind: "buy",
      to: "Received from 0x3dd…aa17",
      when: "Completed · Yesterday",
      coin: "+820.0 ADA",
      usd: "+639.60 USD",
    },
  ];

  const LOGOS = ["Northbank", "Ardent", "Civix", "Kestrel", "Lumen Pay"];

  const money = (n, dp = 2) =>
    "$" +
    n.toLocaleString("en-GB", {
      minimumFractionDigits: dp,
      maximumFractionDigits: dp,
    });

  // $28,200.00 with the pennies set smaller and dimmer.
  const split = (n, dp = 2) => {
    const s = n.toLocaleString("en-GB", {
      minimumFractionDigits: dp,
      maximumFractionDigits: dp,
    });
    const i = s.lastIndexOf(".");
    // Only shrink the fraction when there are whole units in front of it.
    // "$0.7802" split this way reads as a giant "$0".
    if (i < 0 || n < 10) return `$${s}`;
    return `$${s.slice(0, i)}<span class="c">${s.slice(i)}</span>`;
  };
  const pct = (n) => (n >= 0 ? "+" : "") + n.toFixed(2) + "%";

  const icon = (a) =>
    `<span class="coin" style="--tone:${a.tone}"><svg><use href="#c-${a.ic}"/></svg></span>`;
  const iconSm = (a) =>
    `<span class="coin coin--sm" style="--tone:${a.tone}"><svg><use href="#c-${a.ic}"/></svg></span>`;
  const chip = (v) =>
    `<span class="chg ${v >= 0 ? "up" : "down"}"><i>${v >= 0 ? "▲" : "▼"}</i>${pct(v)}</span>`;

  /* ---------- a wobbly line, seeded so it looks the same each load ---------- */
  function series(seed, n = 44, drift = 0.6) {
    let x = seed,
      out = [],
      v = 50;
    for (let i = 0; i < n; i++) {
      x = (x * 1103515245 + 12345) % 2147483648; // tiny LCG, no Math.random
      v += (x / 2147483648 - 0.5) * 14 + drift;
      out.push(v);
    }
    return out;
  }

  let sparkN = 0;
  function sparkSVG(
    data,
    colour,
    { w = 300, h = 80, width = 1.5, area = false } = {},
  ) {
    const lo = Math.min(...data),
      hi = Math.max(...data),
      span = hi - lo || 1;
    const pad = width + 1;
    // straight segments, corners left sharp — smoothing them is what makes
    // a sparkline look like stock art rather than a price.
    const d = data
      .map(
        (v, i) =>
          `${i ? "L" : "M"}${((i / (data.length - 1)) * w).toFixed(2)},` +
          `${(pad + (1 - (v - lo) / span) * (h - pad * 2)).toFixed(2)}`,
      )
      .join(" ");
    // The fill needs its own gradient, and a gradient needs an id that is
    // unique on the page — several sparklines share this function.
    const id = `sg${++sparkN}`;
    const fill = area
      ? `
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="${colour}" stop-opacity=".24"/>
        <stop offset="1" stop-color="${colour}" stop-opacity="0"/>
      </linearGradient></defs>
      <path d="${d} L${w},${h} L0,${h} Z" fill="url(#${id})" stroke="none"/>`
      : "";
    return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">${fill}
      <path d="${d}" fill="none" stroke="${colour}" stroke-width="${width}"
            stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
    </svg>`;
  }

  function donutSVG(buckets, size = 160) {
    // The radius has to come FROM the size. A hard-coded radius is drawn
    // outside the viewBox at small sizes and gets squared off by the edges.
    const mid = size / 2;
    const w = size * 0.15; // stroke thickness
    const R = mid - w / 2 - 1; // outer edge lands just inside
    const C = 2 * Math.PI * R;
    const gap = size * 0.028;
    let at = 0;
    const rings = buckets
      .map((b) => {
        const len = (b.pct / 100) * C;
        const ring = `<circle cx="${mid}" cy="${mid}" r="${R.toFixed(2)}" fill="none" stroke="${b.tone}"
         stroke-width="${w.toFixed(2)}" stroke-dasharray="${Math.max(len - gap, 1).toFixed(2)} ${(C - len + gap).toFixed(2)}"
         stroke-dashoffset="${(-at).toFixed(2)}" transform="rotate(-90 ${mid} ${mid})"/>`;
        at += len;
        return ring;
      })
      .join("");
    return `<svg viewBox="0 0 ${size} ${size}" role="img" aria-label="Portfolio allocation">${rings}</svg>`;
  }

  /* ---------- routing: landing / login / app ---------- */
  function route() {
    const h = location.hash.replace(/^#\/?/, "");
    let view = "landing";
    if (h === "login") view = "login";
    if (h === "app") view = signedIn() ? "app" : "login"; // no sneaking in
    root.dataset.view = view;
    window.scrollTo(0, 0);
    if (view === "app") paint();
  }

  const signedIn = () => {
    try {
      return sessionStorage.getItem("mrd-in") === "1";
    } catch (e) {
      return false;
    }
  };
  const setIn = (v) => {
    try {
      v
        ? sessionStorage.setItem("mrd-in", "1")
        : sessionStorage.removeItem("mrd-in");
    } catch (e) {}
  };

  window.addEventListener("hashchange", route);

  /* ---------- login ---------- */
  $("#loginForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const email = $("#email").value.trim().toLowerCase();
    const pass = $("#password").value;
    const err = $("#loginErr");

    if (email === DEMO.email && pass === DEMO.password) {
      err.hidden = true;
      setIn(true);
      $("#whoName").textContent = DEMO.email;
      // Setting the hash to the value it already holds fires no hashchange,
      // which happens every time someone is bounced here FROM #/app.
      // So move the hash and then route by hand rather than waiting.
      if (location.hash === "#/app") route();
      else location.hash = "#/app";
    } else {
      err.hidden = false;
      err.textContent =
        "That's not the demo login. Use demo@meridian.app / meridian2026.";
    }
  });

  $("#signout").addEventListener("click", () => setIn(false));

  /* ---------- theme ---------- */
  const SHADE = { dark: "#0a0e18", light: "#f6f7f9" };
  // Dark unless someone has chosen otherwise. The OS appearance setting
  // deliberately does NOT get a vote here — a machine in Light mode was
  // silently serving the inverted theme to people who had never asked.
  const current = () => root.dataset.theme || "dark";

  function setTheme(mode) {
    root.dataset.theme = mode;
    const m = $("#themecolor");
    if (m) m.setAttribute("content", SHADE[mode]);
    try {
      localStorage.setItem("mrd-theme", mode);
    } catch (e) {}
    paintLanding(); // charts use theme colours
    if (root.dataset.view === "app") paint();
  }

  $$("#theme, #theme2").forEach((btn) =>
    btn.addEventListener("click", () => {
      const next = current() === "dark" ? "light" : "dark";
      if (!document.startViewTransition || calm.matches) return setTheme(next);
      document.startViewTransition(() => setTheme(next));
    }),
  );

  /* ---------- landing ---------- */
  function paintLanding() {
    $("#logos").innerHTML = LOGOS.map(
      (n) => `
      <li><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round">
        <path d="m12 3 8.5 4.8v8.4L12 21l-8.5-4.8V7.8z"/></svg>${n}</li>`,
    ).join("");

    /* coin cards — label, disc, name, price. nothing else. */
    $("#coinCards").innerHTML =
      ASSETS.map(
        (a, i) => `
      <article class="card">
        <p class="card__tag">${a.tag}</p>
        <div class="card__nm">${icon(a)}<b>${a.name}</b></div>
        <div class="card__px">
          <span class="amt" data-px="${a.sym}">${split(a.price, a.price < 10 ? 4 : 2)}</span>
          <span data-chgwrap="${a.sym}">${chip(a.chg)}</span>
        </div>
      </article>`,
      ).join("") +
      `<article class="card">
           <p class="card__tag">Cash balance</p>
           <div class="card__nm"><span class="coin" style="--tone:#7b8496"><svg><use href="#c-cash"/></svg></span><b>US Dollar</b></div>
           <div class="card__px"><span class="amt">$15,860<span class="c">.00</span></span><span class="chg up"><i>▲</i>+2.50%</span></div>
         </article>`;

    /* the avatar stack. Invented initials on brand-neutral discs — the
       reference uses photographs, which would be real people's faces. */
    const FACES = [
      ["AO", "#f7931a"],
      ["MR", "#627eea"],
      ["KD", "#19c8a0"],
      ["TS", "#8f7bd4"],
      ["JL", "#e0797a"],
      ["PN", "#5b6476"],
    ];
    $("#faces").innerHTML = FACES.map(
      ([i, t]) => `<li style="background:${t}">${i}</li>`,
    ).join("");

    /* the big chart with coin nodes sitting on the line */
    const bc = $("#bigChart");
    if (bc) bc.innerHTML = bigChartSVG();

    const g = $("#globe");
    if (g) g.innerHTML = globeSVG();

    buildOrbit();
  }

  /* The orbit.

     Everything is a percentage of a square box, so the only numbers here
     are geometry. Depth is faked honestly: a coin's distance from you is
     just where it sits on the ellipse, and that one number drives its
     size, its brightness and whether it paints over the core or under
     it. Doing it by hand costs about thirty lines and avoids the whole
     category of browser compositing bugs that CSS 3D opens up.        */
  const ORB = { cx: 50, cy: 50, rx: 41, ry: 17.5, period: 34000 };

  function buildOrbit() {
    const host = $("#orbitNodes"),
      spokes = $("#orbitSpokes");
    if (!host || !spokes) return;

    host.innerHTML =
      ASSETS.map(
        (a) => `<b class="orbit__chip" style="--tone:${a.tone}">
          <svg><use href="#c-${a.ic}"/></svg></b>`,
      ).join("") + ASSETS.map(() => `<i class="orbit__pip"></i>`).join("");

    spokes.innerHTML = ASSETS.map(
      (a) => `<line class="orbit__spoke" stroke="${a.tone}"/>`,
    ).join("");

    const chips = [...host.querySelectorAll(".orbit__chip")];
    const pips = [...host.querySelectorAll(".orbit__pip")];
    const lines = [...spokes.querySelectorAll(".orbit__spoke")];
    const comet = $(".orbit__comet");
    const n = chips.length,
      step = (Math.PI * 2) / n;

    /* one bright arc, about a seventh of the way round, chasing the coins */
    let cometLen = 0;
    if (comet) {
      cometLen = comet.getTotalLength();
      comet.setAttribute(
        "stroke-dasharray",
        `${(cometLen * 0.14).toFixed(2)} ${cometLen.toFixed(2)}`,
      );
    }

    /* one coin's position at phase p, plus how near it is to you */
    const at = (t) => {
      const x = ORB.cx + ORB.rx * Math.cos(t);
      const y = ORB.cy + ORB.ry * Math.sin(t);
      return { x, y, near: (Math.sin(t) + 1) / 2 }; // 0 = far side, 1 = near
    };

    function frame(phase) {
      chips.forEach((el, i) => {
        const { x, y, near } = at(phase + i * step);
        const scale = 0.68 + 0.46 * near;
        el.style.left = x + "%";
        el.style.top = y + "%";
        el.style.transform = `translate(-50%,-50%) scale(${scale.toFixed(3)})`;
        el.style.opacity = (0.52 + 0.48 * near).toFixed(3);
        /* the core sits at z-index 5; a coin on the near side goes over
           it, one on the far side goes under. That swap is the entire
           illusion. */
        el.style.zIndex = near > 0.5 ? 9 : 1;

        /* the spoke stops short of the core so it never crosses its face */
        const L = lines[i];
        L.setAttribute("x1", ORB.cx + (x - ORB.cx) * 0.34);
        L.setAttribute("y1", ORB.cy + (y - ORB.cy) * 0.34);
        L.setAttribute("x2", x);
        L.setAttribute("y2", y);
        L.setAttribute("opacity", (0.18 + 0.52 * near).toFixed(3));
      });

      pips.forEach((el, i) => {
        const { x, y, near } = at(phase + i * step + step / 2);
        el.style.left = x + "%";
        el.style.top = y + "%";
        el.style.transform = `translate(-50%,-50%) scale(${(0.7 + 0.5 * near).toFixed(3)})`;
        el.style.opacity = (0.3 + 0.7 * near).toFixed(3);
        el.style.zIndex = near > 0.5 ? 8 : 1;
      });

      if (comet)
        comet.setAttribute(
          "stroke-dashoffset",
          (phase / (Math.PI * 2)) * cometLen,
        );
    }

    const still = matchMedia("(prefers-reduced-motion: reduce)");
    let raf = null;
    const start = performance.now();

    const tick = (now) => {
      frame(-((now - start) / ORB.period) * Math.PI * 2);
      raf = requestAnimationFrame(tick);
    };

    const run = () => {
      cancelAnimationFrame(raf);
      raf = null;
      if (still.matches) {
        frame(-0.6);
        return;
      } // one pleasant still
      raf = requestAnimationFrame(tick);
    };
    run();
    still.addEventListener("change", run);

    /* nothing to animate while it is off screen or the tab is hidden */
    const io = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting && !still.matches && raf === null)
          raf = requestAnimationFrame(tick);
        else if (!e.isIntersecting && raf !== null) {
          cancelAnimationFrame(raf);
          raf = null;
        }
      },
      { threshold: 0 },
    );
    io.observe($("#orbit"));
  }

  function globeSVG(size = 420) {
    const R = size / 2 - 8,
      mid = size / 2;
    const LAT = 15,
      LON = 46;
    let out = "",
      seed = 20261108;
    const rnd = () =>
      (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
    const cells = [];

    for (let i = 0; i < LAT; i++) {
      const lat = ((-78 + (156 * i) / (LAT - 1)) * Math.PI) / 180;
      for (let j = 0; j < LON; j++) {
        const lon = (j / LON) * Math.PI * 2 + 0.35;
        const z = Math.cos(lat) * Math.cos(lon); // towards the viewer
        if (z <= 0.02) continue; // back of the sphere
        cells.push({
          x: mid + R * Math.cos(lat) * Math.sin(lon),
          y: mid - R * Math.sin(lat),
          z,
        });
      }
    }
    // far dots first, so near ones sit on top
    cells.sort((p, q) => p.z - q.z);
    for (const c of cells) {
      const lit = rnd() < 0.055 && c.z > 0.45;
      out += `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}"
               r="${(0.5 + c.z * 2.1).toFixed(2)}"
               fill="${lit ? "var(--mint)" : "currentColor"}"
               opacity="${lit ? 0.95 : (0.06 + c.z * 0.5).toFixed(2)}"/>`;
    }

    return `<svg viewBox="0 0 ${size} ${size}" role="img"
                 aria-label="A globe, indicating worldwide coverage"
                 style="color:var(--ink)">
      <defs><radialGradient id="gsh" cx="32%" cy="26%" r="78%">
        <stop offset="0" stop-color="var(--mint)" stop-opacity=".10"/>
        <stop offset="1" stop-color="var(--mint)" stop-opacity="0"/>
      </radialGradient></defs>
      <circle cx="${mid}" cy="${mid}" r="${R}" fill="url(#gsh)"
              stroke="color-mix(in srgb, var(--mint) 26%, transparent)" stroke-width="1"/>
      ${out}
    </svg>`;
  }

  /* A line with coin discs pinned to three of its points. The nodes are
     placed BY the line's own geometry, not by eye, so they stay on it at
     every width. */
  function bigChartSVG(w = 560, h = 320) {
    const data = series(3307, 26, 1.4);
    const lo = Math.min(...data),
      hi = Math.max(...data),
      span = hi - lo || 1;
    const at = (i) => [
      (i / (data.length - 1)) * w,
      14 + (1 - (data[i] - lo) / span) * (h - 28),
    ];
    const d = data
      .map(
        (_, i) =>
          `${i ? "L" : "M"}${at(i)[0].toFixed(1)},${at(i)[1].toFixed(1)}`,
      )
      .join(" ");
    const [ex, ey] = at(data.length - 1);

    const nodes = [
      [4, "btc", "#f7931a"],
      [12, "ada", "#3468d1"],
      [19, "eth", "#627eea"],
    ]
      .map(([i, ic, tone]) => {
        const [x, y] = at(i);
        // The size has to live on the <use>, not on a wrapping <svg>. A
        // <symbol> carries its own viewBox, so a bare <use> inside a nested
        // <svg> sizes itself to the OUTER viewport — which drew each coin
        // glyph at the full width of the chart.
        return `<g transform="translate(${x.toFixed(1)} ${y.toFixed(1)})" color="#fff">
            <circle r="17" fill="${tone}" stroke="var(--bg)" stroke-width="3"/>
            <use href="#c-${ic}" x="-9" y="-9" width="18" height="18"/>
          </g>`;
      })
      .join("");

    return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet" role="img"
                 aria-label="Portfolio value over time">
      <path d="${d} L${w},${h} L0,${h} Z" fill="url(#fade)" stroke="none"/>
      <defs><linearGradient id="fade" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="var(--mint)" stop-opacity=".16"/>
        <stop offset="1" stop-color="var(--mint)" stop-opacity="0"/>
      </linearGradient></defs>
      <path d="${d}" fill="none" stroke="var(--mint)" stroke-width="2"
            stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
      <circle cx="${ex.toFixed(1)}" cy="${ey.toFixed(1)}" r="4.5" fill="var(--mint)"/>
      ${nodes}
    </svg>`;
  }

  /* ---------- dashboard ---------- */
  function paint() {
    const invested = ASSETS.reduce((s, a) => s + a.price * a.held, 0);
    const total = invested + ACCOUNTS[0].value + ACCOUNTS[1].value;
    ACCOUNTS[2].value = invested;

    $("#balance").innerHTML = split(total);
    const dayChg = ASSETS.reduce(
      (s, a) => s + (a.price * a.held * a.chg) / 100,
      0,
    );
    const d = $("#balanceDelta");
    d.textContent = `${dayChg >= 0 ? "▲" : "▼"} ${money(Math.abs(dayChg))} · ${pct((dayChg / total) * 100)} today`;
    d.classList.toggle("down", dayChg < 0);
    /* the one big line on the dashboard carries the warm accent, so the
       panel has a colour of its own instead of repeating the green. */
    $("#balSpark").innerHTML = sparkSVG(series(4242, 64, 0.9), "var(--amber)", {
      w: 600,
      h: 140,
      width: 1.6,
      area: true,
    });

    /* four coin cards */
    $("#assetCards").innerHTML = ASSETS.map(
      (a, i) => `
      <article class="asset">
        <div class="asset__h">${iconSm(a)}
          <span class="asset__nm"><b>${a.name}</b><span>${a.sym}</span></span>
        </div>
        <span class="spark">${sparkSVG(
          series(i * 613 + 7, 26, a.chg >= 0 ? 0.7 : -0.7),
          a.chg >= 0 ? "var(--mint)" : "var(--down)",
          { w: 220, h: 38 },
        )}</span>
        <div class="asset__r">
          <span class="asset__p amt" data-px="${a.sym}">${split(a.price, a.price < 10 ? 4 : 2)}</span>
          <span data-chgwrap="${a.sym}">${chip(a.chg)}</span>
        </div>
      </article>`,
    ).join("");

    /* top assets list */
    $("#topAssets").innerHTML = ASSETS.map(
      (a) => `
      <li class="row">${icon(a)}
        <span class="row__nm"><b>${a.name}</b><span>${a.sym}</span></span>
        <span class="row__r">
          <b data-px="${a.sym}">${money(a.price, a.price < 10 ? 4 : 2)}</b>
          <span class="${a.chg >= 0 ? "up" : "down"}" data-chg="${a.sym}">${pct(a.chg)}</span>
        </span>
      </li>`,
    ).join("");

    /* allocation */
    $("#donut").innerHTML = donutSVG(BUCKETS);
    $("#allocTotal").innerHTML = split(total);
    $("#legend").innerHTML = BUCKETS.map(
      (b) => `<li><i style="background:${b.tone}"></i>${b.name}</li>`,
    ).join("");

    /* right column account pills */
    $("#pills").innerHTML = ACCOUNTS.map((acc) =>
      acc.on
        ? `
      <button class="pill-acc is-on" type="button">
        ${icon(acc)}
        <span class="pill-acc__n">${acc.name}</span>
        ${chip(acc.chg)}
        <span class="pill-acc__a amt" id="cryptoVal">${split(acc.value)}</span>
      </button>`
        : `
      <button class="pill-acc" type="button">
        ${icon(acc)}
        <span class="pill-acc__n">${acc.name}</span>
        ${chip(acc.chg)}
      </button>`,
    ).join("");

    estimate();

    $("#tx").innerHTML = TX.map(
      (t) => `
      <li>
        <span class="tx__d ${t.kind}"></span>
        <span class="tx__m"><b>${t.to}</b><span>${t.when}</span></span>
        <span class="tx__a ${t.kind === "buy" ? "pos" : ""}"><b>${t.coin}</b><span>${t.usd}</span></span>
      </li>`,
    ).join("");
  }

  function estimate() {
    const eth = ASSETS.find((a) => a.sym === "ETH");
    const amt = parseFloat($("#buyAmt").value) || 0;
    const out = amt * eth.price;
    const rate = $("#legRate"),
      legOut = $("#legOut"),
      est = $("#buyEst");
    if (rate) rate.textContent = `1 ETH = ${money(eth.price)}`;
    if (legOut)
      legOut.innerHTML = `${out.toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}<em>USD</em>`;
    if (est) est.textContent = `Fee ${money(out * 0.0015)} · settles instantly`;
  }

  let toastT;
  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastT);
    toastT = setTimeout(() => {
      t.hidden = true;
    }, 2600);
  }
  $("#seg").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    $$("#seg button").forEach((x) => x.classList.toggle("is-on", x === b));
  });
  $("#buyAmt").addEventListener("input", estimate);
  const acts = document.querySelector(".acts");
  if (acts)
    acts.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      toast(`${b.dataset.act} — demo only, nothing moved`);
    });
  $("#buyBtn").addEventListener("click", () => {
    const amt = parseFloat($("#buyAmt").value) || 0;
    if (amt <= 0) return toast("Enter an amount above zero");
    toast("Demo only — nothing was bought");
  });

  /* ---------- reveal on scroll ---------- */
  function reveals() {
    const items = $$(".reveal");
    if (!items.length) return;
    if (calm.matches || !("IntersectionObserver" in window)) {
      return items.forEach((el) => el.classList.add("in"));
    }
    const io = new IntersectionObserver(
      (entries, obs) => {
        entries.forEach((en) => {
          // Intersecting, OR already scrolled past above the viewport. Without
          // that second case, jumping straight down (End key, an anchor link, a
          // restored scroll position) leaves everything it skipped permanently
          // invisible — those sections never got a frame on screen to observe.
          if (!en.isIntersecting && en.boundingClientRect.bottom > 0) return;
          en.target.classList.add("in");
          obs.unobserve(en.target);
        });
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.04 },
    );
    items.forEach((el) => io.observe(el));
  }

  /* ---------- prices drift, so it feels alive ---------- */
  setInterval(() => {
    if (calm.matches) return;
    let tick = Date.now() % 2147483648;
    ASSETS.forEach((a) => {
      tick = (tick * 1103515245 + 12345) % 2147483648;
      const nudge = (tick / 2147483648 - 0.5) * (a.price * 0.0016);
      a.price = Math.max(a.price + nudge, 0.01);
      a.chg = Math.max(-9.99, Math.min(9.99, a.chg + (nudge / a.price) * 100));
    });
    $$("[data-px]").forEach((el) => {
      const a = ASSETS.find((x) => x.sym === el.dataset.px);
      if (!a) return;
      const dp = a.price < 10 ? 4 : 2;
      el.innerHTML = el.classList.contains("amt")
        ? split(a.price, dp)
        : money(a.price, dp);
    });
    $$("[data-chg]").forEach((el) => {
      const a = ASSETS.find((x) => x.sym === el.dataset.chg);
      if (!a) return;
      el.textContent = pct(a.chg);
      el.classList.toggle("up", a.chg >= 0);
      el.classList.toggle("down", a.chg < 0);
    });
    $$("[data-chgwrap]").forEach((el) => {
      const a = ASSETS.find((x) => x.sym === el.dataset.chgwrap);
      if (a) el.innerHTML = chip(a.chg);
    });
    if (root.dataset.view === "app") {
      const invested = ASSETS.reduce((s, a) => s + a.price * a.held, 0);
      const total = invested + ACCOUNTS[0].value + ACCOUNTS[1].value;
      $("#balance").innerHTML = split(total);
      const cv = $("#cryptoVal");
      if (cv) cv.innerHTML = split(invested);
      const at = $("#allocTotal");
      if (at) at.innerHTML = split(total);
      estimate();
    }
  }, 2400);

  /* ---------- go ---------- */
  root.dataset.theme = current();
  const meta = $("#themecolor");
  if (meta) meta.setAttribute("content", SHADE[current()]);
  paintLanding();
  reveals();
  route();
})();

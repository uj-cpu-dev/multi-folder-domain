/* ──────────────────────────────────────────────────────────────
   ORSA PARCELS — SITE CONFIG

   This is the only file you edit to change what the page says.
   Prices, phone numbers, locations, headings — all of it lives here.

   You never touch index.html or index.css to change wording.
   Edit a value below, save, refresh the page. That's the whole loop.

   Rules:
     • Keep the quotes. "£8.40" not £8.40
     • Keep the commas between items
     • A list in [square brackets] can be any length — add or remove freely
   ────────────────────────────────────────────────────────────── */

window.SITE = {
  /* ── Brand & page meta ───────────────────────────────────── */
  brand: {
    name: "Orsa", // bold part of the logo
    nameThin: "Parcels", // lighter part of the logo
    domain: "orsaparcels.com",
  },

  meta: {
    title: "Orsa Parcels — The Gulf courier",
    description:
      "Collection from your door, tracked the whole way, delivered when we said it would be. Next day, economy and pallet freight across the world.",
  },

  /* ── Contact ─────────────────────────────────────────────────
     Written once here, used in three places on the page.
     The mailto: and tel: links are built automatically.
     ────────────────────────────────────────────────────────── */
  contact: {
    email: "inf@orsaparcels.com",
    phone: "+971 4 097 1749",
  },

  /* ── Top navigation ──────────────────────────────────────── */
  nav: {
    links: [
      { label: "Services", href: "#services" },
      { label: "How it works", href: "#how" },
      { label: "Coverage", href: "#coverage" },
      { label: "Track", href: "#track" },
    ],
    ghostButton: "Track a parcel",
    solidButton: "Get a quote",
  },

  /* ── Hero ────────────────────────────────────────────────── */
  hero: {
    eyebrow: "Collecting across the gulf, seven days a week",
    titleLead: "Parcels that arrive",
    titleAccent: "when we said", // the highlighted words
    titleTail: "they would.",
    lede: "Door-to-door collection, one tracking number from pickup to signature, and a person on the end of the phone when something needs a human.",
    facts: [
      { value: "3", label: "service levels" },
      { value: "7", label: "days a week" },
      {
        value: "The Gulf",
        label: "collection & delivery",
      },
    ],
  },

  /* ── Tracking box ────────────────────────────────────────── */
  tracking: {
    action: "tracking/", // where the form submits
    label: "Tracking number",
    prefix: "ORS",
    placeholder: "0000 0000 0000",
    button: "Track",
    hint: "Your number is on the collection receipt and in the confirmation email.",
  },

  /* ── Services ────────────────────────────────────────────────
     THE RATE CARD. Change prices here and nowhere else.
     Add a fourth service by copying one block and editing it.
     feature: true gives the card the highlighted treatment.
     ────────────────────────────────────────────────────────── */
  services: {
    kicker: "Services",
    title: "Three ways to send it.",
    lede: "Same collection, same tracking, same people. The difference is how fast it moves.",
    items: [
      {
        tag: "Next day",
        title: "Overnight",
        feature: false,
        body: "Booked before the afternoon cut-off, collected the same day, delivered the next working day. For the ones that can't wait.",
        list: [
          "Pre-noon option available",
          "Signature on delivery",
          "Live tracking from collection",
        ],
        pricePrefix: "from",
        price: "$38.40",
        priceSuffix: "/ parcel",
      },
      {
        tag: "Most used",
        title: "Economy",
        feature: true,
        body: "Two to three working days, the same care, noticeably less money. What most of our customers send most of the time.",
        list: [
          "Two to three working days",
          "Signature on delivery",
          "Live tracking from collection",
        ],
        pricePrefix: "from",
        price: "$54.90",
        priceSuffix: "/ parcel",
      },
      {
        tag: "Heavy & bulk",
        title: "Pallet & freight",
        feature: false,
        body: "Quarter, half and full pallets, tail-lift where you need it. Quoted properly rather than guessed from a weight band.",
        list: [
          "Tail-lift on request",
          "Booked delivery windows",
          "Dedicated contact per account",
        ],
        pricePrefix: "quoted",
        price: "per load",
        priceSuffix: "", // empty means no "/ parcel" bit
      },
    ],
  },

  /* ── How it works ────────────────────────────────────────── */
  how: {
    kicker: "How it works",
    title: "Three steps, and then it's our problem.",
    steps: [
      {
        no: "01",
        title: "Book it",
        body: "Tell us where it's going and roughly what it weighs. You get a price before you commit, not after.",
      },
      {
        no: "02",
        title: "We collect",
        body: "From your door, your unit or your shop, in a window you chose. No printing labels at the post office.",
      },
      {
        no: "03",
        title: "It arrives",
        body: "One tracking number the whole way, a photo or signature at the door, and a real person if it goes sideways.",
      },
    ],
  },

  /* ── Coverage — the locations ────────────────────────────── */
  coverage: {
    kicker: "Coverage",
    title: "Dubai, the UAE and the wider Gulf.",
    lede: "Daily collections across Dubai, Abu Dhabi and Sharjah, with the Northern Emirates and wider GCC on scheduled services. Remote desert sites, offshore islands and free zones are quoted individually — we'd rather tell you the real price than surprise you with a surcharge.",
    button: "Check your area",
    regions: [
      { code: "DXB", name: "Dubai & Sharjah" },
      { code: "AUH", name: "Abu Dhabi & Al Ain" },
      { code: "NE", name: "Northern Emirates (RAK, Ajman, UAQ, Fujairah)" },
      {
        code: "GCC",
        name: "Scheduled GCC services (KSA, Qatar, Oman, Kuwait, Bahrain)",
      },
      { code: "FZ", name: "Free Zones & Ports (JAFZA, DAFZA, KIZAD)" },
      { code: "REM", name: "Remote desert & offshore, quoted" },
    ],
  },

  /* ── Quote form ──────────────────────────────────────────────
     action is where the form posts. Until you set it to a real
     endpoint (Formspree, Basin, your own API), the form looks
     finished but goes nowhere. Don't ship it empty.
     ────────────────────────────────────────────────────────── */
  quote: {
    kicker: "Get a quote",
    title: "Tell us the two postcodes.",
    lede: "A price, not a range. Usually back within the hour on a working day, and a person reads every one.",
    points: [
      "No account, no sign-up",
      "The price we quote is the price we charge",
      "Held for seven days",
    ],
    action: "",
    fields: {
      fromLabel: "Collect from",
      fromPlaceholder: "E8 3DL",
      toLabel: "Deliver to",
      toPlaceholder: "M20 2RN",
      weightLabel: "Weight",
      weightPlaceholder: "2.4",
      weightUnit: "kg",
      serviceLabel: "Service",
      emailLabel: "Where shall we send the price?",
      emailPlaceholder: "you@company.com",
      notesLabel: "Anything we should know?",
      notesPlaceholder: "Fragile, tail-lift needed, goes out every Friday…",
    },
    /* The dropdown builds itself from services.items above, so
       renaming a service renames it here too. This is the only
       extra choice that isn't a real service. */
    serviceExtraOption: "Not sure — tell me",
    button: "Send it",
    smallPrintBefore: "Rather talk? ",
    smallPrintAfter: ". We don't pass your details to anyone.",
  },

  /* ── Footer ──────────────────────────────────────────────── */
  footer: {
    tagline: "The Gulf. Collection, tracking, delivery.",
    columns: [
      {
        heading: "Services",
        links: [
          { label: "Next day", href: "#services" },
          { label: "Economy", href: "#services" },
          { label: "Pallet & freight", href: "#services" },
        ],
      },
      {
        heading: "Company",
        links: [
          { label: "How it works", href: "#how" },
          { label: "Coverage", href: "#coverage" },
          { label: "Get a quote", href: "#quote" },
        ],
      },
    ],
    contactHeading: "Contact",
    copyright: "© 2026 Orsa Parcels",
  },
};

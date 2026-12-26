"""The Compose and Lists screens.

Kept out of ui.py because that file already owns the shell — the
sidebar, the dashboard and the stylesheet — and this is the one screen
where a mistake sends email. It is easier to be careful about a file
that does one thing.

Every state the page can be in is decided here rather than in the
browser, so what the page says and what the server will do cannot drift
apart: if the Arm button is enabled, arm() will accept; if it is locked,
arm() will refuse, for the reason printed next to it.
"""
from __future__ import annotations

import html as _html
import json

import maildoc
import mailscore

E = _html.escape

FONTS = ("Arial", "Helvetica", "Georgia", "Times New Roman", "Verdana",
         "Tahoma", "Trebuchet MS", "Courier New")

SVG = ('<svg width=15 height=15 viewBox="0 0 20 20" fill=none '
       'stroke=currentColor stroke-width="1.7" stroke-linecap=round '
       'stroke-linejoin=round>{}</svg>')

ICONS = {
    "left": SVG.format('<path d="M3 5h14M3 10h9M3 15h12"/>'),
    "centre": SVG.format('<path d="M3 5h14M6 10h8M4 15h12"/>'),
    "right": SVG.format('<path d="M3 5h14M8 10h9M5 15h12"/>'),
    "ul": SVG.format(
        '<circle cx="4" cy="5" r="1.3" fill=currentColor stroke=none />'
        '<circle cx="4" cy="10" r="1.3" fill=currentColor stroke=none />'
        '<circle cx="4" cy="15" r="1.3" fill=currentColor stroke=none />'
        '<path d="M8 5h9M8 10h9M8 15h9"/>'),
    "ol": SVG.format(
        '<path d="M8 5h9M8 10h9M8 15h9"/>'
        '<text x="1.5" y="7" font-size="6" fill=currentColor '
        'stroke=none>1</text>'
        '<text x="1.5" y="12.5" font-size="6" fill=currentColor '
        'stroke=none>2</text>'
        '<text x="1.5" y="18" font-size="6" fill=currentColor '
        'stroke=none>3</text>'),
    "link": SVG.format(
        '<path d="M8.5 11.5a3.5 3.5 0 0 0 5 0l2.5-2.5a3.54 3.54 0 0 0-5-5'
        'L9.6 5.4"/><path d="M11.5 8.5a3.5 3.5 0 0 0-5 0L4 11a3.54 3.54 0 '
        '0 0 5 5l1.4-1.4"/>'),
    "img": SVG.format('<rect x="2.5" y="3.5" width="15" height="13" '
                      'rx="2" /><circle cx="7" cy="8" r="1.4" />'
                      '<path d="M3 14l4-4 4 4 3-3 3 3"/>'),
    "quote": SVG.format('<path d="M7 6v5H3V8a2 2 0 0 1 2-2zm9 0v5h-4V8a2 2 '
                        '0 0 1 2-2z"/><path d="M3 11c0 2 1 3 3 3m7-3c0 2 1 '
                        '3 3 3"/>'),
    "hl": SVG.format('<path d="M5 13l6-6 3 3-6 6H5z"/><path d="M3 17h14"/>'),
    "clear": SVG.format('<path d="M7 6h10M11 6l-3 11M4.5 11h7"/>'),
    "colour": ('<svg width=15 height=15 viewBox="0 0 20 20" fill=none>'
               '<text x="3.5" y="13" font-size="11" font-weight="600" '
               'fill=currentColor>A</text><rect x="3" y="15" width="14" '
               'height="3" rx="1.2" fill="#c42f49"/></svg>'),
}


def _btn(cmd, title, label, extra=""):
    return (f'<button type=button data-cmd="{cmd}" title="{E(title)}"'
            f'{extra}>{label}</button>')


def toolbar(fields) -> str:
    opts = "".join(f'<option value="{E(f)}">{E(f)}</option>' for f in FONTS)
    sizes = "".join(
        f'<option value="{v}"{" selected" if v == "3" else ""}>{n}</option>'
        for v, n in (("1", "Small"), ("3", "Normal"), ("5", "Large"),
                     ("7", "Huge")))
    fld = "".join(f'<button type=button data-field="{E(f)}">{E(f)}</button>'
                  for f in fields) or \
        '<span class=none>Upload a list and its columns appear here</span>'
    return (
        '<div class=tb>'
        '<span class=modes role=group aria-label="Editing mode">'
        '<button type=button id=modedesign class=on>Design</button>'
        '<button type=button id=modehtml>HTML</button></span>'
        '<i class=sep></i>'
        f'<select data-cmd=fontName title=Font style="width:84px">{opts}'
        '</select>'
        f'<select data-cmd=fontSize title=Size style="width:72px">{sizes}'
        '</select>'
        '<i class=sep></i>'
        + _btn("bold", "Bold", "<b>B</b>")
        + _btn("italic", "Italic", "<i>I</i>")
        + _btn("underline", "Underline", "<u>U</u>")
        + _btn("strikeThrough", "Strikethrough", "<s>S</s>")
        + '<i class=sep></i>'
        + _btn("foreColor", "Text colour", ICONS["colour"])
        + _btn("hiliteColor", "Highlight", ICONS["hl"])
        + '<i class=sep></i>'
        + _btn("justifyLeft", "Align left", ICONS["left"])
        + _btn("justifyCenter", "Centre", ICONS["centre"])
        + _btn("justifyRight", "Align right", ICONS["right"])
        + _btn("insertUnorderedList", "Bulleted list", ICONS["ul"])
        + _btn("insertOrderedList", "Numbered list", ICONS["ol"])
        + _btn("formatBlock:blockquote", "Quote", ICONS["quote"])
        + '<i class=sep></i>'
        + _btn("createLink", "Link", ICONS["link"])
        + _btn("insertImage", "Image", ICONS["img"])
        + _btn("removeFormat", "Clear formatting", ICONS["clear"])
        + '<i class=sep></i>'
        + '<button type=button class=fld id=fieldbtn>+ Field</button>'
        f'<div class=fldmenu id=fldmenu>{fld}</div>'
        '</div>')


# The link editor. A browser prompt() gives one field and no way to take
# a link off again, which is why this is markup rather than a one-liner.
LINK_PANEL = (
    '<div class=pop id=linkpop hidden>'
    '<h4 id=linkhead>Link</h4>'
    '<label for=linktext>Text</label>'
    '<input id=linktext placeholder="what the reader sees">'
    '<label for=linkurl>Address</label>'
    '<input id=linkurl placeholder="https://" spellcheck=false '
    'autocapitalize=off>'
    '<p class=err id=linkerr hidden></p>'
    '<div class=row>'
    '<button type=button class="btn ghost" id=linkremove>Remove</button>'
    '<button type=button class=btn id=linkapply>Apply</button>'
    '</div>'
    '<p class=hint style="font-size:11px;margin:10px 0 0">Shown as a '
    'normal link. In the plain-text copy it becomes '
    '<span class=mono>text (https://\u2026)</span>, so nothing is lost.'
    '</p></div>'
)


def _flag(check) -> str:
    cost = f' <span class=cost>&minus;{check.cost}</span>' if check.cost \
        else ""
    return (f'<div class="flag {check.kind}"><s></s><div>{E(check.title)}'
            f'{cost}<em>{E(check.note)}</em></div></div>')


def panel(subject: str, html: str) -> str:
    doc = maildoc.Document(subject=subject, html=html)
    sc = mailscore.score(subject, html, doc.text)
    flags = "".join(_flag(c) for c in sc.checks)
    return (
        '<div class=card style="margin:0"><div class=ch>'
        '<h2 style="font-size:13px">What filters see</h2></div>'
        f'<div class=scorebox><b class="s-{sc.kind}">{sc.value}</b>'
        '<i>out of 100</i></div>'
        f'{flags}'
        '<p class=hint style="margin-top:13px">Advisory, not a block. The '
        'button works at any score &mdash; this is here so the trade is in '
        'front of you rather than a surprise three weeks from now.</p>'
        '</div>')


def _steps(has_body, tested_at, armed, remaining, window_text):
    def step(state, n, title, note):
        return (f'<div class="step {state}"><n>{n}</n><div>{E(title)}'
                f'<em>{E(note)}</em></div></div>')

    s1 = "done" if has_body else "now"
    s2 = "done" if tested_at else ("now" if has_body else "")
    s3 = "done" if armed else ("now" if tested_at else "")
    return (
        step(s1, "1", "Write or paste the message",
             "Formatting is yours. It is converted to inline styles on "
             "save, because email clients ignore stylesheets.")
        + step(s2, "2", "Send yourself one test copy",
               "Arming stays locked until a copy of this exact text has "
               "gone out." if not tested_at
               else f"Sent {tested_at[:16].replace('T', ' ')}. Editing "
                    "anything clears this.")
        + step(s3, "3", "Arm the run",
               f"{remaining} on the list. {window_text}"))


def _pick_domain(ledger, ids: dict, now, note: str,
                 note_kind: str) -> str:
    """Which domain am I writing as? Asked, never assumed."""
    msg = f'<div class="note {note_kind}">{E(note)}</div>' if note else ""
    cards = ""
    for name in sorted(ids):
        who = ids[name]
        live = ledger.armed(name, now)
        if live and live.get("paused"):
            state, cls = "paused", "p-hm"
        elif live:
            state, cls = f"armed, {ledger.remaining(name, now)} to go", "p-ok"
        else:
            state, cls = "nothing armed today", "p-no"
        cards += (
            f'<a class=pickrow href="/?tab=messages&domain={E(name)}">'
            f'<span class=dmeta><b>{E(who.domain)}</b>'
            f'<em>{E(who.header)}</em></span>'
            f'<span class="pill {cls}">{E(state)}</span></a>')
    return (
        msg +
        '<div class=card><div class=ch><h2>Which domain?</h2></div>'
        '<p class=hint style="margin:0 0 13px">A message is armed for one '
        'domain at a time, and each one runs on its own &mdash; arming '
        'here does not touch the others. Pick one to write as.</p>'
        + cards + '</div>')


def compose_view(ledger, ids: dict, now, *, sender: str, subject: str,
                 body: str, list_id, note: str = "", note_kind: str = "ok",
                 confirm_test: str = "", columns=(), scope: str = "") -> str:
    """The whole flow: write, test, arm."""
    if not ids:
        return ('<div class=card><div class=ch><h2>Compose</h2></div>'
                '<p class=hint>No sender is configured, so there is '
                'nothing to write from.</p></div>')
    # Arming belongs to exactly one domain. With none picked and more
    # than one to choose from, show the choice rather than quietly
    # defaulting — the failure mode of guessing is arming the wrong
    # domain and not noticing until the mail has gone.
    if not scope and len(ids) > 1:
        return _pick_domain(ledger, ids, now, note, note_kind)
    sender = scope or (sender if sender in ids else sorted(ids)[0])
    who = ids[sender]
    armed = ledger.armed(sender, now)
    tested_at = ledger.tested(sender, subject, body)
    remaining = ledger.remaining(sender, now)
    # Before arming, the number that matters is what the
    # chosen list would send to, not what is armed (nothing).
    ready = ledger.ready_count(list_id, now)
    lists = ledger.lists()
    drafts = ledger.drafts()
    window = ledger.window_text()

    # The caller says whether this went well. Sniffing the text for the
    # word "not" turned "a <style> block cannot travel in email" into a
    # red failure banner on a message that had just been sent perfectly.
    msg = (f'<div class="note {note_kind}">{E(note)}</div>') if note else ""
    if confirm_test:
        msg += (
            '<div class="note warn"><b>Outside the sending window.</b> '
            f'{E(confirm_test)} A test copy goes only to an address in '
            '<span class=mono>testRecipients</span> — your own inbox — but '
            'it is still a real message through the provider and it still '
            'counts against today&rsquo;s allowance.</div>')

    # ---- armed: the page stops being an editor and becomes a receipt --
    if armed:
        doc = maildoc.Document(subject=armed["subject"], html=armed["html"])
        paused = bool(armed.get("paused"))
        return (
            msg +
            '<div class=card><div class=ch><h2>'
            f'{"Paused" if paused else "Armed"} &mdash; '
            f'{E(who.domain)}</h2></div>'
            + (f'<div class="note warn"><b>Paused.</b> {remaining} still to '
               f'go and nothing further will send until you resume. '
               f'Subject: &ldquo;{E(armed["subject"])}&rdquo;.</div>'
               if paused else
               f'<div class="note ok"><b>Armed for {E(who.domain)}.</b> '
               f'{remaining} still to go, {E(window)}, from '
               f'{E(who.header)}. Subject: &ldquo;{E(armed["subject"])}'
               '&rdquo;.</div>')
            + '<div class=env style="margin:13px 0"><div class=bd>'
            f'{E(doc.text)}</div></div>'
            '<div class=acts>'
            '<form method=post action="/pause" style="display:inline">'
            f'<input type=hidden name=sender value="{E(sender)}">'
            f'<input type=hidden name=paused value="{"0" if paused else "1"}">'
            f'<button class="btn{"" if paused else " ghost"}" type=submit>'
            f'{"Resume the run" if paused else "Pause the run"}</button>'
            '</form>'
            '<form method=post action="/disarm" style="display:inline">'
            f'<input type=hidden name=sender value="{E(sender)}">'
            '<button class="btn ghost" type=submit>Cancel and edit</button>'
            '</form></div>'
            '<p class=hint style="margin-top:11px">'
            + ('Paused keeps the message and the list. Resuming picks up '
               'where it stopped. To change the wording, cancel &mdash; '
               'the text comes back into the box, and a new test copy is '
               'needed before it can be armed again, so what goes out is '
               'always something you have seen.'
               if paused else
               'Pausing stops the next message without losing this one. '
               'Cancelling throws the arm away and puts the text back in '
               'the box. Either way, anything already sent has gone.')
            + '</p></div>')

    # ---- the editor ------------------------------------------------
    sel_sender = "".join(
        f'<option value="{E(n)}"{" selected" if n == sender else ""}>'
        f'{E(n)} &mdash; {E(ids[n].address)}</option>' for n in sorted(ids))
    sel_list = '<option value="">No list &mdash; nothing will send</option>'
    sel_list += "".join(
        f'<option value="{l["id"]}"'
        f'{" selected" if str(l["id"]) == str(list_id) else ""}>'
        f'{E(l["name"])} ({l["usable"]})</option>' for l in lists)

    chips = "".join(
        f'<button class=chip type=button data-draft="{E(d["name"])}">'
        f'{E(d["name"])}</button>' for d in drafts) or \
        '<span class=hint>None saved yet.</span>'

    can_arm = bool(tested_at) and bool(subject.strip()) and bool(body.strip())
    why = ("" if can_arm else
           "Locked until a test copy of this exact text has gone out.")

    # While a confirmation is pending, the row is that question and
    # nothing else. Leaving Save draft and Arm alongside it put two
    # gradient buttons in one row and three ways out of a yes-or-no.
    if confirm_test:
        to = sorted(ledger.cfg["testRecipients"])
        actions = (
            '<div class=acts>'
            '<button class=btn type=submit name=do value=test-anyway>'
            'Send it anyway</button>'
            '<button class="btn ghost" type=submit name=do value=save>'
            'Not now, just save it</button>'
            f'<span class=hint>Goes only to '
            f'<span class=mono>{E(to[0]) if to else "no one"}</span>.</span>'
            '</div>')
    else:
        actions = (
            '<div class=acts>'
            '<button class="btn ghost" type=submit name=do value=save>'
            'Save draft</button>'
            '<button class="btn ghost" type=submit name=do value=test>'
            'Send me a test copy</button>'
            f'<button class=btn type=submit name=do value=arm'
            f'{"" if can_arm else " disabled"}>Arm today&rsquo;s run</button>'
            + (f'<span class=hint>{E(why)}</span>' if why else "")
            + '</div>')

    return (
        msg +
        '<div class=card><div class=ch><h2>Today&rsquo;s message &mdash; '
        f'{E(who.domain)}</h2></div>'
        '<p class=hint style="margin:0 0 4px">Nothing goes out from this '
        'domain until a message here is armed. Right now <b>nothing is '
        'armed</b>, so today&rsquo;s run will send zero.</p>'
        + _steps(bool(body.strip()), tested_at, None, ready, window)
        + '</div>'

        f'<form method=post action="/compose" id=composeform'
        f' data-sender="{E(sender, quote=True)}">'
        f'<input type=hidden name=html id=htmlfield>'
        '<div class=card><div class=ch><h2>Compose</h2></div>'
        '<div class=cmp><div>'
        f'<div class=drafts><span>Load a draft</span>{chips}'
        '<em>Saved here, not in git. Editing one never needs a push.</em>'
        '</div>'
        '<div class=aud><span>From</span>'
        f'<select name=sender onchange="this.form.action=\'/compose\';'
        'this.form.submit()">' + sel_sender + '</select>'
        '<span>Send to</span>'
        f'<select name=list_id>{sel_list}</select>'
        f'<span class=nums><span><b>{ready}</b> ready</span></span>'
        '</div>'
        '<div class=subj><input name=subject aria-label=Subject '
        f'value="{E(subject, quote=True)}" placeholder="Subject line">'
        '</div>'
        + '<div class=edwrap>' + toolbar(columns) +
        f'<div class=ed id=editor contenteditable=true spellcheck=true>'
        f'{body or "<p><br></p>"}</div>'
        '<textarea class=src id=htmlsource spellcheck=false hidden '
        'aria-label="HTML source"></textarea>'
        + LINK_PANEL + '</div>'
        + '<div class=restored id=restored hidden></div>'
        + actions
        + '</div>'
        f'<div>{panel(subject, body)}</div>'
        '</div></div></form>')


def lists_view(ledger, funnel_rows=None, note: str = "",
               now=None) -> str:
    lists = ledger.lists()
    msg = f'<div class="note bad">{E(note)}</div>' if note else ""

    report = ""
    if funnel_rows:
        rows = "".join(
            f'<div class="{"tot" if label == "ready to send" else ""}'
            f'{" cut" if count < 0 else ""}"><b>'
            f'{"&minus;" + str(abs(count)) if count < 0 else count}</b>'
            f'<span>{E(label)}{f"<em>{E(why)}</em>" if why else ""}</span>'
            '</div>' for count, label, why in funnel_rows)
        report = ('<div class=card><div class=ch><h2>That upload</h2></div>'
                  f'<div class=funnel>{rows}</div></div>')

    if lists:
        parts = []
        for l in lists:
            p = (ledger.list_progress(l["id"], now)
                 if now is not None else None)
            bar = ""
            if p and p["total"]:
                done = round(100 * p["sent"] / p["total"])
                who = ", ".join(f"{k} {v}" for k, v in sorted(p["by"].items()))
                bar = (
                    f'<div class=bar><span style="width:{done}%"></span></div>'
                    f'<em><b>{p["sent"]}</b> sent'
                    + (f' ({E(who)})' if who else "")
                    + f' &middot; <b>{p["left"]}</b> still to go'
                    + (f' &middot; {p["cooling"]} waiting out the cooldown'
                       if p["cooling"] else "")
                    + (f' &middot; {p["held"]} role addresses held'
                       if p["held"] else "")
                    + '</em>')
            parts.append(
                '<div class=listrow><div><b>' + E(l["name"]) + '</b>'
                + (f'<em>from {E(l["source"])}</em>' if l["source"] else "")
                + bar
                + ('<em>columns: ' + E(", ".join(l["columns"])) + '</em>'
                   if l["columns"] else "")
                + '</div>'
                '<form method=post action="/list-delete">'
                f'<input type=hidden name=id value="{l["id"]}">'
                '<button class="btn ghost" type=submit>Delete</button>'
                '</form></div>')
        body = ("".join(parts)
                + '<p class=hint style="margin:13px 0 0">A list is a queue. '
                  'Whichever domain reaches an address first takes it, and '
                  'no other domain can send to it again from this list '
                  '&mdash; so the same CSV can be shared without anyone '
                  'hearing from you twice.</p>')
    else:
        body = ('<p class=hint>No lists yet. Upload a CSV and every cell '
                'is scanned for an address &mdash; it does not need a '
                'column called &ldquo;email&rdquo;.</p>')

    return (
        msg + report +
        '<div class=card><div class=ch><h2>Upload a list</h2></div>'
        '<form method=post action="/upload" enctype="multipart/form-data">'
        '<div class=aud><input type=file name=file accept=".csv,.tsv,.txt" '
        'required>'
        '<input name=name placeholder="Name this list" required '
        'style="flex:1;min-width:140px">'
        '<button class=btn type=submit>Scan it</button></div>'
        '<p class=hint style="margin:9px 0 0">Every cell is read, so an '
        'address in a notes column is still found. The other columns are '
        'kept so a list can be filtered later.</p>'
        '</form></div>'
        '<div class=card><div class=ch><h2>Lists</h2></div>'
        + body + '</div>')


# The editor's behaviour. Kept here next to the markup it drives.
SCRIPT = r"""
<script>
(function(){
  var ed=document.getElementById('editor');
  if(!ed)return;
  var form=document.getElementById('composeform');
  var field=document.getElementById('htmlfield');

  function cmd(c,v){try{document.execCommand(c,false,v||null);}catch(e){}}

  document.querySelectorAll('.tb [data-cmd]').forEach(function(el){
    if(el.tagName==='SELECT'){
      el.addEventListener('change',function(){
        ed.focus();cmd(el.dataset.cmd,el.value);});
      return;
    }
    el.addEventListener('mousedown',function(e){e.preventDefault();});
    el.addEventListener('click',function(e){
      var c=el.dataset.cmd;
      ed.focus();
      if(c==='createLink'){
        // Without this the same click reaches the document listener
        // below and shuts the panel in the frame it opened.
        e.stopPropagation();
        openLink();
        return;
      }
      if(c==='insertImage'){
        var i=window.prompt('Image address (https://...)','https://');
        if(i){cmd('insertImage',i);}
        return;
      }
      if(c==='foreColor'||c==='hiliteColor'){
        var col=window.prompt('Colour (name or #rrggbb)','#c42f49');
        if(col){cmd(c,col);}
        return;
      }
      if(c.indexOf('formatBlock:')===0){
        cmd('formatBlock','<'+c.split(':')[1]+'>');return;
      }
      cmd(c);
      el.classList.toggle('on');
    });
  });

  // ---- the link panel -------------------------------------------
  // A selection does not survive clicking into a text box, so the range
  // is saved when the panel opens and put back when Apply is pressed.
  var pop=document.getElementById('linkpop');
  var txt=document.getElementById('linktext');
  var url=document.getElementById('linkurl');
  var err=document.getElementById('linkerr');
  var head=document.getElementById('linkhead');
  var rm=document.getElementById('linkremove');
  var savedRange=null, editing=null;

  function anchorAt(node){
    while(node&&node!==ed){
      if(node.nodeType===1&&node.tagName==='A')return node;
      node=node.parentNode;
    }
    return null;
  }
  function saveRange(){
    var s=window.getSelection();
    if(s&&s.rangeCount&&ed.contains(s.anchorNode)){
      savedRange=s.getRangeAt(0).cloneRange();
      return savedRange;
    }
    savedRange=null;return null;
  }
  function showErr(m){err.textContent=m;err.hidden=!m;}
  function closeLink(){pop.hidden=true;editing=null;showErr('');}

  function openLink(){
    var r=saveRange();
    var sel=window.getSelection();
    editing=(sel&&sel.rangeCount)?anchorAt(sel.anchorNode):null;
    if(editing){
      head.textContent='Edit link';
      txt.value=editing.textContent;
      url.value=editing.getAttribute('href')||'';
      rm.hidden=false;
    }else{
      head.textContent='Link';
      txt.value=r?String(r).trim():'';
      url.value='https://';
      rm.hidden=true;
    }
    showErr('');
    pop.hidden=false;
    url.focus();
    url.select();
  }

  function validUrl(v){
    var x=v.trim().toLowerCase();
    return (x.indexOf('https://')===0||x.indexOf('http://')===0||
            x.indexOf('mailto:')===0)&&v.trim().length>9;
  }

  function applyLink(){
    var u=url.value.trim(), t=txt.value.trim();
    if(!validUrl(u)){
      showErr('Needs to start with https:// or mailto: — '+
              'anything else is stripped before sending.');
      url.focus();return;
    }
    if(!t){t=u;}
    if(editing){
      editing.setAttribute('href',u);
      editing.textContent=t;
      closeLink();ed.focus();return;
    }
    ed.focus();
    var s=window.getSelection();
    if(savedRange){s.removeAllRanges();s.addRange(savedRange);}
    var r=s.rangeCount?s.getRangeAt(0):null;
    if(!r){closeLink();return;}
    // Built as a node rather than pasted as HTML, so a bracket or an
    // ampersand in the text cannot become markup.
    var a=document.createElement('a');
    a.setAttribute('href',u);
    a.textContent=t;
    r.deleteContents();
    r.insertNode(a);
    // Put the caret after the link rather than inside it, or the next
    // thing typed joins the link.
    var after=document.createRange();
    after.setStartAfter(a);after.collapse(true);
    s.removeAllRanges();s.addRange(after);
    closeLink();
  }

  function removeLink(){
    if(editing&&editing.parentNode){
      var parent=editing.parentNode;
      while(editing.firstChild){
        parent.insertBefore(editing.firstChild,editing);
      }
      parent.removeChild(editing);
    }
    closeLink();ed.focus();
  }

  if(pop){
    document.getElementById('linkapply')
      .addEventListener('click',applyLink);
    rm.addEventListener('click',removeLink);
    url.addEventListener('keydown',function(e){
      if(e.key==='Enter'){e.preventDefault();applyLink();}
      if(e.key==='Escape'){closeLink();ed.focus();}});
    txt.addEventListener('keydown',function(e){
      if(e.key==='Enter'){e.preventDefault();applyLink();}
      if(e.key==='Escape'){closeLink();ed.focus();}});
    pop.addEventListener('click',function(e){e.stopPropagation();});
    document.addEventListener('click',function(e){
      if(!pop.hidden&&!pop.contains(e.target)) closeLink();});
  }

  var fb=document.getElementById('fieldbtn');
  var fm=document.getElementById('fldmenu');
  if(fb&&fm){
    fb.addEventListener('click',function(e){
      e.stopPropagation();fm.classList.toggle('open');});
    document.addEventListener('click',function(){fm.classList.remove('open');});
    fm.querySelectorAll('[data-field]').forEach(function(b){
      b.addEventListener('mousedown',function(e){e.preventDefault();});
      b.addEventListener('click',function(){
        ed.focus();cmd('insertText','{{'+b.dataset.field+'}}');
        fm.classList.remove('open');});
    });
  }

  // A paste is the main way something unwanted gets in. Taking the
  // plain text and letting the person re-format is both safer and, in
  // practice, what they wanted: pasted Word styling never matches.
  ed.addEventListener('paste',function(e){
    e.preventDefault();
    var t=(e.clipboardData||window.clipboardData).getData('text/plain');
    cmd('insertText',t);
  });

  // ---- Design / HTML ---------------------------------------------
  // Two views of one message. Whichever is in front is the truth when
  // the form is submitted, so there is never a question of which one
  // was sent — and the server sanitises either way, so pasting a whole
  // template in is safe even though most of it may not survive.
  var src=document.getElementById('htmlsource');
  var bDesign=document.getElementById('modedesign');
  var bHtml=document.getElementById('modehtml');
  var toolbar=document.querySelector('.tb');
  var sourceMode=false;

  function tidy(html){
    // Just enough line breaking to be readable. Not a formatter: it
    // must not change what the markup means.
    return String(html||'')
      .replace(/></g,'>\n<')
      .replace(/\n{2,}/g,'\n')
      .trim();
  }

  function setMode(toSource){
    if(toSource===sourceMode)return;
    if(toSource){
      src.value=tidy(ed.innerHTML);
      ed.hidden=true;src.hidden=false;
      bHtml.classList.add('on');bDesign.classList.remove('on');
      toolbar.classList.add('sourcemode');
      if(pop)pop.hidden=true;
      src.focus();
    }else{
      // Straight into the editor: the browser parses it, and anything
      // it will not accept is also something a mail client would not.
      ed.innerHTML=src.value;
      src.hidden=true;ed.hidden=false;
      bDesign.classList.add('on');bHtml.classList.remove('on');
      toolbar.classList.remove('sourcemode');
      ed.focus();
    }
    sourceMode=toSource;
  }

  if(src&&bDesign&&bHtml){
    bDesign.addEventListener('click',function(){setMode(false);});
    bHtml.addEventListener('click',function(){setMode(true);});
  }

  if(form){form.addEventListener('submit',function(e){
    field.value=sourceMode?src.value:ed.innerHTML;
    // Once it is armed the message lives on the server, so the local
    // copy would only come back later as a ghost.
    var who=e.submitter&&e.submitter.value;
    if(who==='arm'){forget();}else{store();}
  });}

  // ---- keeping what you typed ------------------------------------
  // The server renders an empty box on any page load that is not
  // loading a named draft or showing an armed run. That means a
  // refresh, a tab change, a logout or an expired session all used to
  // throw away whatever was half-written. This keeps a copy in the
  // browser as you type and offers it back, so the only way to lose
  // work is to say so.
  var subjIn=document.querySelector('.subj input[name=subject]');
  var restored=document.getElementById('restored');
  var KEY='sender-compose:'+(form?form.dataset.sender||'':'');
  var saveTimer=null;

  function store(){
    if(!form)return;
    try{
      var payload={s:subjIn?subjIn.value:'',
                   h:sourceMode?src.value:ed.innerHTML,
                   t:Date.now()};
      if(!payload.s.trim()&&!stripped(payload.h)){
        localStorage.removeItem(KEY);return;
      }
      localStorage.setItem(KEY,JSON.stringify(payload));
    }catch(e){}
  }
  function stripped(html){
    var d=document.createElement('div');
    d.innerHTML=html||'';
    return (d.textContent||'').trim();
  }
  function later(){clearTimeout(saveTimer);saveTimer=setTimeout(store,600);}
  function forget(){try{localStorage.removeItem(KEY);}catch(e){}}

  function offerBack(){
    if(!form||!restored)return;
    var blank=(!subjIn||!subjIn.value.trim())&&!stripped(ed.innerHTML);
    if(!blank)return;                    // the server gave us something
    var raw=null;
    try{raw=localStorage.getItem(KEY);}catch(e){return;}
    if(!raw)return;
    var kept;
    try{kept=JSON.parse(raw);}catch(e){forget();return;}
    if(!kept||(!kept.s&&!stripped(kept.h))){forget();return;}
    if(subjIn)subjIn.value=kept.s||'';
    ed.innerHTML=kept.h||'<p><br></p>';
    var when=kept.t?new Date(kept.t):null;
    restored.innerHTML='';
    var span=document.createElement('span');
    span.textContent='Put back what you had written'+
      (when?' at '+when.toTimeString().slice(0,5):'')+
      '. It was kept in this browser, not sent anywhere.';
    var drop=document.createElement('button');
    drop.type='button';drop.textContent='Clear it and start fresh';
    drop.addEventListener('click',function(){
      if(subjIn)subjIn.value='';
      ed.innerHTML='<p><br></p>';
      forget();restored.hidden=true;ed.focus();
    });
    restored.appendChild(span);restored.appendChild(drop);
    restored.hidden=false;
  }

  if(form){
    ed.addEventListener('input',later);
    if(src)src.addEventListener('input',later);
    if(subjIn)subjIn.addEventListener('input',later);
    // A closing tab gets no debounce, so write immediately as it goes.
    window.addEventListener('pagehide',store);
    document.addEventListener('visibilitychange',function(){
      if(document.visibilityState==='hidden')store();});
    offerBack();
  }

  document.querySelectorAll('[data-draft]').forEach(function(b){
    b.addEventListener('click',function(){
      window.location='/?tab=messages&draft='+
        encodeURIComponent(b.dataset.draft);});
  });
})();
</script>
"""

CSS = """
<style>
.cmp{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;
 align-items:start}
@media(max-width:1000px){.cmp{grid-template-columns:minmax(0,1fr)}}
.hint{font-size:12.5px;color:var(--soft);line-height:1.5}
.drafts{display:flex;flex-wrap:wrap;gap:7px;align-items:center;
 margin:0 0 13px;font-size:12.5px}
.drafts span{color:var(--soft);margin-right:3px}
.drafts em{font-style:normal;color:var(--faint);font-size:11.5px;
 flex-basis:100%}
.chip{background:var(--card-2);border:1px solid var(--line);color:var(--ink);
 border-radius:99px;padding:5px 12px;font:500 12.5px sans-serif;cursor:pointer}
.chip:hover{border-color:var(--c-send);color:var(--c-send)}
.aud{display:flex;flex-wrap:wrap;gap:10px;align-items:center;
 padding:11px 13px;background:var(--card-2);border:1px solid var(--line);
 border-radius:9px;margin:0 0 13px;font-size:13px}
.aud select,.aud input{background:var(--card);border:1px solid var(--line);
 color:var(--ink);border-radius:7px;padding:7px 10px;font:inherit;
 font-size:13px}
.aud .nums{margin-left:auto;font-size:12px;color:var(--soft)}
.aud .nums b{color:var(--ink);font-weight:600}
.subj{display:flex;gap:10px;align-items:center;margin:0 0 12px}
.subj input{flex:1;min-width:0;background:var(--card-2);
 border:1px solid var(--line);color:var(--ink);border-radius:9px;
 padding:10px 12px;font:inherit;font-size:14px}
.subj input:focus{outline:2px solid var(--c-send);outline-offset:1px}
.tb{display:flex;flex-wrap:wrap;gap:3px;padding:7px;background:var(--card-2);
 border:1px solid var(--line);border-bottom:0;border-radius:9px 9px 0 0;
 position:relative}
.tb button{display:inline-flex;align-items:center;justify-content:center}
.tb button,.tb select{background:transparent;border:1px solid transparent;
 color:var(--ink);border-radius:6px;min-width:28px;height:29px;padding:0 5px;
 font-size:13px;cursor:pointer;line-height:1}
.tb button:hover,.tb select:hover{background:var(--track);
 border-color:var(--line)}
.tb button.on{background:var(--c-send);color:#fff;border-color:var(--c-send)}
.tb select{font-size:12px;max-width:96px}
.tb .sep{width:1px;background:var(--line);margin:2px 1px;align-self:stretch}
.tb .fld{background:var(--c-send);color:#fff;font-weight:600;padding:0 10px}
.fldmenu{display:none;position:absolute;right:7px;top:42px;z-index:6;
 background:var(--card);border:1px solid var(--line);border-radius:9px;
 box-shadow:0 12px 30px rgba(0,0,0,.16);padding:6px;min-width:150px;
 max-height:240px;overflow:auto}
.fldmenu.open{display:block}
.fldmenu button{display:block;width:100%;text-align:left;background:none;
 border:0;color:var(--ink);padding:7px 9px;border-radius:6px;cursor:pointer;
 font:500 12.5px ui-monospace,monospace}
.fldmenu button:hover{background:var(--track)}
.fldmenu .none{display:block;padding:8px 9px;font-size:12px;
 color:var(--soft)}
.ed{min-height:320px;max-height:520px;overflow:auto;background:var(--card);
 border:1px solid var(--line);border-radius:0 0 9px 9px;padding:16px 18px;
 font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
 color:var(--ink)}
.ed:focus{outline:0;border-color:var(--c-send)}
.ed p{margin:0 0 11px}
.acts{display:flex;gap:9px;flex-wrap:wrap;margin:15px 0 0;align-items:center}
.btn{background:var(--grad);color:var(--on-grad);border:0;border-radius:9px;
 padding:11px 17px;font:600 13.5px sans-serif;cursor:pointer}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line)}
.btn[disabled]{opacity:.42;cursor:not-allowed}
.bar{height:5px;border-radius:99px;background:var(--track);margin:7px 0 5px;
 overflow:hidden}
.bar span{display:block;height:100%;background:var(--grad)}
.pickrow{display:flex;align-items:center;gap:12px;padding:13px 2px;
 border-top:1px solid var(--line);text-decoration:none;color:var(--ink)}
.pickrow:first-of-type{border-top:0}
.pickrow:hover b{color:var(--c-send)}
.pickrow .dmeta{flex:1;min-width:0}
.pickrow b{display:block;font-size:13.5px;font-family:var(--mono)}
.pickrow em{font-style:normal;display:block;color:var(--soft);font-size:12px;
 margin-top:2px}
.restored{display:flex;gap:10px;align-items:center;flex-wrap:wrap;
 margin:13px 0 0;padding:9px 12px;border-radius:9px;font-size:12.5px;
 background:var(--tint-note);border:1px solid var(--line);color:var(--soft)}
.restored[hidden]{display:none}
.restored button{background:none;border:0;color:var(--c-send);cursor:pointer;
 font:600 12.5px sans-serif;padding:0;text-decoration:underline}
.edwrap{position:relative}
.modes{display:inline-flex;background:var(--card);border:1px solid var(--line);
 border-radius:7px;padding:2px;gap:2px}
.modes button{height:23px;min-width:auto;padding:0 10px;border-radius:5px;
 font:600 11.5px sans-serif;color:var(--soft);border:0;background:none;
 cursor:pointer}
.modes button.on{background:var(--c-send);color:#fff}
.src{display:block;width:100%;box-sizing:border-box;min-height:320px;
 max-height:520px;background:var(--card);border:1px solid var(--line);
 border-radius:0 0 9px 9px;padding:14px 16px;color:var(--ink);
 font:12.5px/1.7 ui-monospace,SFMono-Regular,Menlo,monospace;resize:vertical}
.src[hidden]{display:none}
.src:focus{outline:0;border-color:var(--c-send)}
.tb.sourcemode > *:not(.modes):not(.sep){opacity:.35;pointer-events:none}
.pop{position:absolute;top:46px;right:8px;width:280px;z-index:8;
 background:var(--card);border:1px solid var(--line);border-radius:10px;
 box-shadow:0 14px 34px rgba(0,0,0,.20);padding:13px}
.pop[hidden]{display:none}
@media(max-width:620px){.pop{position:static;width:auto;margin:11px 0 0;
 box-shadow:none}}
.pop h4{margin:0 0 9px;font-size:12px;text-transform:uppercase;
 letter-spacing:.08em;color:var(--soft);font-weight:600}
.pop label{display:block;font-size:11.5px;color:var(--soft);margin:0 0 3px}
.pop input{width:100%;box-sizing:border-box;background:var(--card-2);
 border:1px solid var(--line);color:var(--ink);border-radius:7px;
 padding:7px 9px;font:inherit;font-size:12.5px;margin:0 0 9px}
.pop input:focus{outline:2px solid var(--c-send);outline-offset:1px}
.pop .err{margin:0 0 9px;font-size:11.5px;color:var(--bad)}
.pop .err[hidden]{display:none}
.pop .row{display:flex;gap:7px}
.pop .row .btn{padding:7px 13px;font-size:12.5px;flex:1}
.scorebox{text-align:center;padding:4px 0 12px}
.scorebox b{display:block;font-size:40px;line-height:1;letter-spacing:-1.5px}
.scorebox .s-good{color:var(--good)}
.scorebox .s-warn{color:var(--warn)}
.scorebox .s-bad{color:var(--bad)}
.scorebox i{font-style:normal;font-size:11.5px;color:var(--soft);
 text-transform:uppercase;letter-spacing:.09em}
.flag{display:flex;gap:9px;align-items:flex-start;font-size:12.5px;
 padding:8px 0;border-top:1px solid var(--line);line-height:1.45}
.flag s{text-decoration:none;flex:0 0 7px;height:7px;border-radius:50%;
 margin-top:5px}
.flag.good s{background:var(--good)}
.flag.warn s{background:var(--warn)}
.flag.bad s{background:var(--bad)}
.flag em{font-style:normal;color:var(--soft);display:block;font-size:11.5px;
 margin-top:2px}
.flag .cost{color:var(--soft);font-size:11px}
.step{display:flex;gap:12px;align-items:center;padding:13px 0;
 border-top:1px solid var(--line)}
.step n{flex:0 0 23px;height:23px;border-radius:50%;background:var(--track);
 color:var(--soft);font:600 12px/23px sans-serif;text-align:center}
.step.done n{background:var(--good);color:#fff}
.step.now n{background:var(--c-send);color:#fff}
.step div{flex:1;min-width:0;font-size:13px}
.step div em{font-style:normal;color:var(--soft);display:block;font-size:12px;
 margin-top:2px}
.funnel{font-size:13px}
.funnel div{display:flex;gap:12px;padding:8px 0;
 border-top:1px solid var(--line);align-items:baseline}
.funnel div:first-child{border-top:0}
.funnel b{flex:0 0 62px;text-align:right;font-variant-numeric:tabular-nums}
.funnel em{display:block;font-style:normal;color:var(--soft);font-size:12px;
 margin-top:2px}
.funnel .tot b,.funnel .tot{color:var(--good);font-weight:600}
.funnel .cut b{color:var(--soft)}
.listrow{display:flex;gap:12px;align-items:center;padding:11px 0;
 border-top:1px solid var(--line)}
.listrow:first-of-type{border-top:0}
.listrow div{flex:1;min-width:0;font-size:13.5px}
.listrow em{font-style:normal;display:block;color:var(--soft);
 font-size:12px;margin-top:2px}
</style>
"""


LOGIN_CSS = """
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;
 background:#f7f6f3;color:#16161c;
 font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
@media (prefers-color-scheme:dark){body{background:#0e0e12;color:#edecf2}
 .box{background:#17171d!important;border-color:#26262f!important}
 input{background:#0e0e12!important;border-color:#2c2c36!important;
  color:#edecf2!important}}
.box{width:min(92vw,370px);background:#fff;border:1px solid #e5e3dc;
 border-radius:16px;padding:30px 28px;
 box-shadow:0 18px 50px rgba(0,0,0,.07)}
.mark{width:40px;height:40px;border-radius:11px;
 background:linear-gradient(140deg,#0d8ba3,#6845c0);color:#fff;
 display:grid;place-items:center;font:700 13px sans-serif;
 letter-spacing:.04em;margin:0 0 17px}
h1{font-size:18px;margin:0 0 5px;letter-spacing:-.2px}
p.sub{margin:0 0 21px;font-size:13px;opacity:.62}
label{display:block;font-size:12px;opacity:.68;margin:0 0 5px}
input{width:100%;padding:11px 12px;border:1px solid #e5e3dc;border-radius:9px;
 font:inherit;font-size:14px;background:#faf9f6;margin:0 0 15px}
input:focus{outline:2px solid #0d8ba3;outline-offset:1px}
button{width:100%;padding:12px;border:0;border-radius:9px;
 background:linear-gradient(140deg,#0d8ba3,#6845c0);color:#fff;
 font:600 14px sans-serif;cursor:pointer}
button[disabled]{opacity:.45;cursor:not-allowed}
.msg{font-size:13px;padding:10px 12px;border-radius:9px;margin:0 0 17px;
 background:rgba(196,47,73,.10);color:#c42f49}
.foot{margin:17px 0 0;font-size:11.5px;opacity:.5;line-height:1.5}
.where{display:inline-block;margin:0 0 13px;padding:4px 10px;border-radius:99px;
 background:rgba(13,139,163,.12);color:#0d8ba3;font-size:11px;font-weight:600;
 letter-spacing:.02em}
"""


def login_page(note: str = "", locked_seconds: int = 0,
               configured: bool = True, local: bool = False) -> str:
    """Deliberately says nothing useful to someone who is not UJ.

    No hint about whether the user name was the part that was wrong, no
    product detail, no version. Someone who lands here by scanning for
    open dashboards should learn nothing except that there is a door.
    """
    if not configured:
        note = ("This page has no sign-in configured, so nobody can get "
                "in. Set SENDER_USER and SENDER_PASSWORD_HASH and deploy "
                "again.")
    locked = locked_seconds > 0
    if locked:
        mins = max(1, (locked_seconds + 59) // 60)
        note = (f"Too many attempts. Try again in {mins} "
                f"minute{'s' if mins != 1 else ''}.")
    msg = f'<div class=msg>{E(note)}</div>' if note else ""
    # Before a password is typed, say which copy this is. Two sign-in
    # pages that look identical is how the deployed password gets typed
    # into a copy running on a laptop, or the other way round.
    where = ('<div class=where>On this machine, not the server.<br>'
             'It has its own sign-in &mdash; run <code>signin</code> to see it.</div>'
             if local else "")
    off = " disabled" if (locked or not configured) else ""
    return (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content=\"width=device-width,initial-scale=1\">"
        "<title>Sign in</title><meta name=robots content=\"noindex,nofollow\">"
        f"<style>{LOGIN_CSS}</style></head><body>"
        "<form class=box method=post action=\"/login\">"
        "<div class=mark>SND</div>"
        f"{where}"
        "<h1>Sign in</h1>"
        "<p class=sub>This page can send email. It asks every 24 hours.</p>"
        f"{msg}"
        "<label for=u>User name</label>"
        "<input id=u name=username autocomplete=username autofocus"
        f" spellcheck=false autocapitalize=off{off}>"
        "<label for=p>Password</label>"
        "<input id=p name=password type=password"
        f" autocomplete=current-password{off}>"
        f"<button type=submit{off}>Sign in</button>"
        "<p class=foot>Sessions last 24 hours. Repeated wrong attempts "
        "lock this address out for a quarter of an hour.</p>"
        "</form></body></html>")

/* The words of a tab as paragraphs, lists, tables, code and links. They come from a session, so each part goes in as text:
   nothing here reads markup. An unknown form stays as its own words. */
(function () {
  "use strict";
  var INLINE = /(`[^`\n]+`|\*\*(?:(?!\*\*)[^\n])+\*\*|\[[^\]\n]+\]\([^)\s]+\)|https:\/\/[^\s)`<>|]*[^\s)`<>|.,;:*])/;
  var ITEM = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/, FENCE = /^\s*(```+|~~~+)/, HEAD = /^\s{0,3}#{1,6}\s+(\S.*)$/, RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
  var TABLE = /^\s*\|/, UNDER = /^\s*(?:\|\s*)?:?-+:?\s*(?:\|\s*(?::?-+:?\s*)?)*$/, QUOTE = /^\s*>\s?/;

  function node(tag, kids) { var made = document.createElement(tag); made.append(...kids); return made; }
  function link(address, words) {
    var made = node("a", [words]);
    made.href = address; made.target = "_blank"; made.rel = "noopener noreferrer";
    return made;
  }
  function inline(text) {
    return text.split(INLINE).filter(Boolean).map(function (part) {
      var named = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/.exec(part);
      if (/^`[^`]+`$/.test(part)) { return node("code", [part.slice(1, -1)]); }
      if (/^\*\*.+\*\*$/.test(part)) { return node("strong", inline(part.slice(2, -2))); }
      if (named) { return named[2].indexOf("https://") === 0 ? link(named[2], named[1]) : document.createTextNode(named[1]); }      // a path on this Mac opens nothing here
      return part.indexOf("https://") === 0 ? link(part, part) : document.createTextNode(part);
    });
  }
  function cells(line) { return line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(function (c) { return c.trim().replace(/\\\|/g, "|"); }); }
  function table(head, rows) {
    var body = node("tbody", rows.map(function (r) { return node("tr", r.map(function (c) { return node("td", inline(c)); })); }));
    var made = node("div", [node("table", [node("thead", [node("tr", head.map(function (c) { return node("th", inline(c)); }))]), body])]);
    made.className = "wide";
    made.tabIndex = 0; made.setAttribute("role", "group"); made.setAttribute("aria-label", "Table");      // it scrolls sideways, also with the keys
    return made;
  }

  function blocks(text, depth) {          // `depth`: so many quotes stand around this text
    var out = [], lines = text.split(/\r\n?|[\n\u2028\u2029]/), said = [], lists = [], gap = false, i;
    function flush() { if (said.length) { out.push(node("p", inline(said.join("\n")))); said = []; } }
    function item(m) {
      var deep = m[1].length, tag = /\d/.test(m[2]) ? "ol" : "ul", top, list, row = node("li", inline(m[3]));
      flush();
      while (lists.length > 1 && lists[lists.length - 1].deep > deep) { lists.pop(); }
      top = lists[lists.length - 1];
      if (!top || deep > top.deep + 1 || top.list.localName !== tag) {
        list = node(tag, []);
        if (!top) { out.push(list); } else if (deep > top.deep + 1) { top.list.lastChild.append(list); } else { lists.pop(); out.push(list); }
        lists.push(top = { deep: deep, list: list });
      }
      if (tag === "ol") { row.value = parseInt(m[2], 10); }
      top.list.append(row);
    }
    for (i = 0; i < lines.length; i += 1) {
      var line = lines[i], m = FENCE.exec(line), code = [];
      if (m) {
        flush(); lists = [];
        while (++i < lines.length && lines[i].trim().indexOf(m[1]) !== 0) { code.push(lines[i]); }
        out.push(node("pre", [node("code", [code.join("\n")])]));
      } else if (!line.trim()) { flush(); gap = true; continue; }
      else if (RULE.test(line)) { flush(); lists = []; }
      else if ((m = HEAD.exec(line))) { flush(); lists = []; out.push(node("h4", inline(m[1].replace(/(?<!\S)#+$/, "").trimEnd()))); }
      else if (TABLE.test(line) && UNDER.test(lines[i + 1] || "")) {
        flush(); lists = [];
        var head = cells(line), rows = [];
        for (i += 2; i < lines.length && TABLE.test(lines[i]); i += 1) { rows.push(cells(lines[i])); }
        i -= 1;
        out.push(table(head, rows));
      } else if (depth < 8 && QUOTE.test(line)) {                                    // the page stops at too many quotes inside quotes
        flush(); lists = [];
        for (; i < lines.length && QUOTE.test(lines[i]); i += 1) { code.push(lines[i].replace(QUOTE, "")); }
        i -= 1;
        out.push(node("blockquote", blocks(code.join("\n"), depth + 1)));
      } else if ((m = ITEM.exec(line))) { item(m); }
      else if (lists.length && (!gap || /^\s{2,}/.test(line))) {                      // the rest of the item before
        lists[lists.length - 1].list.lastChild.append(...(gap ? [node("p", inline(line.trim()))] : [document.createTextNode(" "), ...inline(line.trim())]));
      } else { lists = []; said.push(line); }
      gap = false;
    }
    flush();
    return out;
  }
  window.message = { inline: inline, blocks: function (text) { return blocks(text, 0); } };
})();

package main

import (
	"html"
	"regexp"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// Notes could hold HTML and JavaScript, which the client ran, until
// 2026-11-01. Now they're Markdown, and the server converts what's left when
// it saves a note, by what the note uses HTML for (htmlUse):
//   - Formatting (<b>, <a>, ...) becomes Markdown.
//   - A note that holds HTML, like a pasted page or code, keeps all of it,
//     as text.
//
// Either way the stored text has no '<' (it's &lt;), so it's safe even where
// it's read as HTML, as in feed readers. The client does the same when it
// shows a note (legacyToMarkdown() in markdown.js), for revisions saved before
// this and for unsaved text. Keep them the same; testdata/convert.json has the
// tests for both.

type htmlUse int

const (
	// No HTML tags. Others, like <customer>, are text.
	htmlNone htmlUse = iota
	// Only formatting tags.
	htmlFormatting
	// A comment, another HTML tag, or an attribute that only code has.
	htmlSource
)

func wordSet(words string) map[string]bool {
	set := map[string]bool{}
	for _, w := range strings.Fields(words) {
		set[w] = true
	}
	return set
}

// These sets are the same as in markdown.js.
var (
	formattingTags = wordSet(`a b strong i em s strike del u br img hr h1 h2 h3 h4 h5 h6 p
		center font big small blink marquee ul ol li sub sup`)
	sourceTags = wordSet(`abbr address applet area article aside audio base basefont bdi bdo
		blockquote body button canvas caption cite code col colgroup data datalist dd details dfn
		dialog dir div dl dt embed fieldset figcaption figure footer form frame frameset head
		header hgroup html iframe input ins kbd label legend link main map mark math menu meta
		meter nav nobr noframes noscript object optgroup option output param picture pre progress
		q rp rt ruby samp script search section select slot source span style summary svg table
		tbody td template textarea tfoot th thead time title tr track tt var video wbr xmp`)
	blockTags    = wordSet(`p center ul ol`)
	emphasisTags = map[string]string{"b": "**", "strong": "**", "i": "*", "em": "*",
		"s": "~~", "strike": "~~", "del": "~~"}
	plainTags = wordSet(`u font big small blink marquee sub sup`)
)

const (
	// maxConvertDepth is MAX_DEPTH in markdown.js.
	maxConvertDepth = 16
	// parseWorkFactor limits the bytes tag parsing may read, as a multiple of
	// the text's length. Parsing reads normal text about once; only text
	// made to be slow (thousands of unclosed tags) reads it many times, and
	// that's kept as text.
	parseWorkFactor = 10
)

var (
	linkURL  = regexp.MustCompile(`(?i)^(?:(?:https?|ftp)://|mailto:)[^\s\p{Z}\v\x{feff}\x00-\x1f<>"]+$`)
	imageURL = regexp.MustCompile(`(?i)^https?://[^\s\p{Z}\v\x{feff}\x00-\x1f<>"]+$`)
	// An address without its http://. As a link it never worked, but it's kept.
	bareDomain = regexp.MustCompile(`^[\w-]+(?:\.[\w-]+)+(?:[/?#][^\s\p{Z}\v\x{feff}\x00-\x1f<>"]*)?$`)
	// The history note's form, which the client saved along with the notes
	// until 2026-10-26.
	historyForm = regexp.MustCompile(
		`(?is)<div[^>]*>\s*<form[^>]*\saction=["']?load\.py.*?</span>\s*</div>`)
	codeAttr   = regexp.MustCompile(`^(?:class|id|on[a-z]+)$`)
	simpleAttr = regexp.MustCompile(`^[a-z]+$`)
	headingTag = regexp.MustCompile(`^h[1-6]$`)
	// The references charRefs() in webnote.js makes of characters 160-255.
	latin1Ref = regexp.MustCompile(`^&#(?:1[6-9]\d|2[0-4]\d|25[0-5]);`)
)

// storedText returns the text to store for a note's text from the client.
// Both are escape()d, as note text is stored. Text without a '<' has no HTML,
// and is stored as it is.
func storedText(escaped string) string {
	if !strings.Contains(escaped, "<") && !strings.Contains(strings.ToUpper(escaped), "%3C") {
		return escaped
	}
	text := jsUnescape(escaped)
	if !strings.Contains(text, "<") {
		return escaped
	}
	return jsEscape(convertHTML(text))
}

// convertHTML converts a note's text, without its escape()ing.
func convertHTML(text string) string {
	if len(text) < 10000 && strings.Contains(text, "load.py") {
		text = historyForm.ReplaceAllString(text, "")
	}
	switch findHTMLUse(text) {
	case htmlFormatting:
		tokens := tokenizeHTML(text)
		c := converter{tokens, matchTags(tokens)}
		return encodeText(c.convert(0, len(tokens), 0))
	case htmlSource:
		// The character references are part of the source.
		var b strings.Builder
		for i := 0; i < len(text); i++ {
			if text[i] == '&' && !latin1Ref.MatchString(text[i:min(len(text), i+6)]) {
				b.WriteString("&amp;")
			} else {
				b.WriteByte(text[i])
			}
		}
		text = b.String()
	}
	return strings.ReplaceAll(text, "<", "&lt;")
}

// encodeText writes text with the character references that a note's text is
// stored with: for & and <, and for characters 160-255 like charRefs() in
// webnote.js.
func encodeText(s string) string {
	var b strings.Builder
	for _, r := range s {
		switch {
		case r == '&':
			b.WriteString("&amp;")
		case r == '<':
			b.WriteString("&lt;")
		case r >= 160 && r <= 255:
			b.WriteString("&#" + string([]byte{'0' + byte(r/100), '0' + byte(r/10%10), '0' + byte(r%10)}) + ";")
		default:
			b.WriteRune(r)
		}
	}
	return b.String()
}

// An htmlTag is a tag, or text if its name is empty.
type htmlTag struct {
	name   string
	close  bool
	attrs  map[string]string
	source string // the tag as written, or the text
	end    int    // the index after the tag
}

// parseTag parses the tag at s[i] (a '<'), like parseTag() in markdown.js. It
// returns nil if it isn't one, in which case the '<' is text. Comments and
// declarations have no name. It adds the bytes read to work.
func parseTag(s string, i int, work *int) *htmlTag {
	rest := s[i:]
	if strings.HasPrefix(rest, "<!") || strings.HasPrefix(rest, "<?") {
		end, skip := ">", 0
		if strings.HasPrefix(rest, "<!--") {
			end, skip = "-->", 4
		}
		n := strings.Index(rest[skip:], end)
		if n < 0 {
			*work += len(rest)
			return nil
		}
		return &htmlTag{end: i + skip + n + len(end)}
	}
	j := i + 1
	tag := &htmlTag{attrs: map[string]string{}}
	if j < len(s) && s[j] == '/' {
		tag.close = true
		j++
	}
	start := j
	name := func() bool {
		if j >= len(s) || !isLetter(s[j]) {
			return false
		}
		for j < len(s) && (isLetter(s[j]) || s[j] >= '0' && s[j] <= '9' || s[j] == '-') {
			j++
		}
		return true
	}
	if !name() {
		return nil
	}
	if j < len(s) && s[j] == ':' {
		colon := j
		j++
		if !name() {
			j = colon
		}
	}
	tag.name = strings.ToLower(s[start:j])
	if j < len(s) && s[j] != '/' && s[j] != '>' && jsSpaceLen(s[j:]) == 0 {
		return nil // e.g. <http://...>
	}
	defer func() { *work += j - i }()
	space := func() {
		for n := jsSpaceLen(s[j:]); n > 0; n = jsSpaceLen(s[j:]) {
			j += n
		}
	}
	for {
		space()
		if j >= len(s) {
			return nil
		}
		if s[j] == '>' {
			tag.end = j + 1
			tag.source = s[i:tag.end]
			return tag
		}
		if s[j] == '/' {
			j++
			continue
		}
		start := j
		for j < len(s) && !strings.ContainsRune(`/>="'`, rune(s[j])) && jsSpaceLen(s[j:]) == 0 {
			j++
		}
		if start == j {
			j++ // a stray quote or =
			continue
		}
		attr, end := strings.ToLower(s[start:j]), j
		space()
		if j >= len(s) || s[j] != '=' {
			tag.attrs[attr] = ""
			j = end
			continue
		}
		j++
		space()
		if j < len(s) && (s[j] == '"' || s[j] == '\'') {
			n := strings.IndexByte(s[j+1:], s[j])
			if n < 0 {
				j = len(s)
				return nil
			}
			tag.attrs[attr] = s[j+1 : j+1+n]
			j += n + 2
		} else {
			start := j
			for j < len(s) && s[j] != '>' && jsSpaceLen(s[j:]) == 0 {
				j++
			}
			tag.attrs[attr] = s[start:j]
		}
	}
}

func isLetter(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

// isJSSpace reports whether \s matches r in JavaScript.
func isJSSpace(r rune) bool {
	switch {
	case r >= '\t' && r <= '\r', r == ' ', r == 0xa0, r == 0x1680, r >= 0x2000 && r <= 0x200a,
		r == 0x2028, r == 0x2029, r == 0x202f, r == 0x205f, r == 0x3000, r == 0xfeff:
		return true
	}
	return false
}

// jsSpaceLen returns the length of the space s starts with, or 0.
func jsSpaceLen(s string) int {
	if s == "" {
		return 0
	}
	r, n := rune(s[0]), 1
	if r >= utf8.RuneSelf {
		r, n = utf8.DecodeRuneInString(s)
	}
	if !isJSSpace(r) {
		return 0
	}
	return n
}

// findHTMLUse is htmlUse() in markdown.js.
func findHTMLUse(s string) htmlUse {
	use, work := htmlNone, 0
	for i := strings.IndexByte(s, '<'); i >= 0; {
		tag := parseTag(s, i, &work)
		if work > parseWorkFactor*len(s)+1<<20 {
			return htmlSource
		}
		next := i + 1
		if tag != nil && (tag.name == "" || formattingTags[tag.name] || sourceTags[tag.name]) {
			if !formattingTags[tag.name] {
				return htmlSource
			}
			for name := range tag.attrs {
				if codeAttr.MatchString(name) || !simpleAttr.MatchString(name) {
					return htmlSource
				}
			}
			use = htmlFormatting
			next = tag.end
		}
		n := strings.IndexByte(s[next:], '<')
		if n < 0 {
			break
		}
		i = next + n
	}
	return use
}

// tokenizeHTML splits text into text and formatting tags. Other tags stay
// text.
func tokenizeHTML(s string) []htmlTag {
	var tokens []htmlTag
	work, from := 0, 0 // findHTMLUse() checked the work
	for i := 0; i < len(s); {
		n := strings.IndexByte(s[i:], '<')
		if n < 0 {
			break
		}
		i += n
		tag := parseTag(s, i, &work)
		if tag == nil || !formattingTags[tag.name] {
			i++
			continue
		}
		if from < i {
			tokens = append(tokens, htmlTag{source: s[from:i]})
		}
		tokens = append(tokens, *tag)
		i = tag.end
		from = i
	}
	if from < len(s) {
		tokens = append(tokens, htmlTag{source: s[from:]})
	}
	return tokens
}

// matchTags matches the tags that convert() pairs up: the closing token's
// index by the opening one's. <b> and <strong> are the same kind, and so on.
func matchTags(tokens []htmlTag) map[int]int {
	match := map[int]int{}
	open := map[string][]int{}
	for k, t := range tokens {
		kind := emphasisTags[t.name]
		if t.name == "a" || plainTags[t.name] {
			kind = t.name
		}
		if kind == "" {
			continue
		}
		stack := open[kind]
		if !t.close {
			open[kind] = append(stack, k)
		} else if len(stack) > 0 {
			match[stack[len(stack)-1]] = k
			open[kind] = stack[:len(stack)-1]
		}
	}
	return match
}

type converter struct {
	tokens []htmlTag
	match  map[int]int
}

// convert converts tokens[from:to] to Markdown, with character references
// decoded.
func (c converter) convert(from, to, depth int) string {
	var out strings.Builder
	last := byte('\n') // the last byte written; nothing counts as a new line
	write := func(parts ...string) {
		for _, s := range parts {
			if s != "" {
				out.WriteString(s)
				last = s[len(s)-1]
			}
		}
	}
	// Start a line, unless one just started.
	newline := func() {
		if last != '\n' {
			write("\n")
		}
	}
	for k := from; k < to; k++ {
		t := c.tokens[k]
		name := t.name
		heading := headingTag.MatchString(name)
		switch {
		case name == "":
			write(html.UnescapeString(t.source))
		case t.close && !blockTags[name] && name != "li" && !heading:
			// The closing tag of a pair not found below.
		case name == "br":
			write("\n")
		case name == "hr":
			newline()
			write("---\n")
		case heading:
			newline()
			if !t.close {
				write(strings.Repeat("#", int(name[1]-'0')), " ")
			}
		case name == "li":
			newline()
			if !t.close {
				write("- ")
			}
		case blockTags[name]:
			newline()
		case name == "img":
			if src := attrURL(t.attrs["src"]); imageURL.MatchString(src) {
				write("![", linkText(html.UnescapeString(t.attrs["alt"])), "](", escapeURL(src), ")")
			} else {
				write(t.source)
			}
		default: // a, emphasisTags and plainTags
			end, ok := c.match[k]
			if !ok || end >= to {
				write(t.source) // unclosed, so maybe not meant as a tag
				continue
			}
			if depth >= maxConvertDepth {
				continue // drop the tag, keep its text
			}
			inner := c.convert(k+1, end, depth+1)
			k = end
			left := strings.TrimLeftFunc(inner, isJSSpace)
			lead := inner[:len(inner)-len(left)]
			core := strings.TrimRightFunc(left, isJSSpace)
			trail := left[len(core):]
			if name == "a" {
				href := attrURL(t.attrs["href"])
				web := linkURL.MatchString(href)
				switch {
				case !web || strings.Contains(core, "\n"):
					write(inner)
					if web && core != "" {
						write(" <", href, ">")
					} else if bareDomain.MatchString(href) && core != href {
						write(" (", href, ")")
					}
				case core == "" || core == href:
					write(lead, "<", href, ">", trail)
				default:
					write(lead, "[", linkText(core), "](", escapeURL(href), ")", trail)
				}
			} else if plainTags[name] || core == "" || strings.Contains(core, "\n") {
				write(inner)
			} else {
				mark := emphasisTags[name]
				write(lead, mark, core, mark, trail)
			}
		}
	}
	return out.String()
}

// attrURL decodes a URL attribute. Browsers encoded spaces in URLs.
func attrURL(s string) string {
	return strings.ReplaceAll(strings.TrimFunc(html.UnescapeString(s), isJSSpace), " ", "%20")
}

// linkText escapes the text of a [text](url): unmatched brackets would end it
// early. Matched brackets stay, so an image can be a link's text.
func linkText(s string) string {
	s = strings.ReplaceAll(s, `\`, `\\`)
	unmatched := map[int]bool{}
	var open []int
	for i := 0; i < len(s); i++ {
		switch s[i] {
		case '\\':
			i++
		case '[':
			open = append(open, i)
		case ']':
			if len(open) > 0 {
				open = open[:len(open)-1]
			} else {
				unmatched[i] = true
			}
		}
	}
	for _, i := range open {
		unmatched[i] = true
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if unmatched[i] {
			b.WriteByte('\\')
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

// escapeURL escapes the characters that would end the URL in [text](url).
var escapeURL = strings.NewReplacer(" ", "%20", "(", "%28", ")", "%29").Replace

// jsUnescape is JavaScript's unescape(): %uXXXX and %XX are UTF-16 code
// units, and anything else stays. Lone surrogates become U+FFFD.
func jsUnescape(s string) string {
	units := make([]uint16, 0, len(s))
	hex := func(from, n int) (uint16, bool) {
		if from+n > len(s) {
			return 0, false
		}
		var v uint16
		for _, c := range []byte(s[from : from+n]) {
			if !isHex(c) {
				return 0, false
			}
			v = v<<4 | uint16(unhex(c))
		}
		return v, true
	}
	for i := 0; i < len(s); {
		if s[i] == '%' {
			if i+1 < len(s) && s[i+1] == 'u' {
				if v, ok := hex(i+2, 4); ok {
					units = append(units, v)
					i += 6
					continue
				}
			} else if v, ok := hex(i+1, 2); ok {
				units = append(units, v)
				i += 3
				continue
			}
		}
		r, n := utf8.DecodeRuneInString(s[i:])
		units = utf16.AppendRune(units, r)
		i += n
	}
	return string(utf16.Decode(units))
}

// jsEscape is JavaScript's escape(), the format note text is stored in.
func jsEscape(s string) string {
	const digits = "0123456789ABCDEF"
	b := make([]byte, 0, len(s)+len(s)/2)
	var units []uint16
	for _, r := range s {
		if r < utf8.RuneSelf && (isLetter(byte(r)) || r >= '0' && r <= '9' || strings.ContainsRune("@*_+-./", r)) {
			b = append(b, byte(r))
			continue
		}
		units = utf16.AppendRune(units[:0], r)
		for _, u := range units {
			if u > 0xff {
				b = append(b, '%', 'u', digits[u>>12], digits[u>>8&15], digits[u>>4&15], digits[u&15])
			} else {
				b = append(b, '%', digits[u>>4], digits[u&15])
			}
		}
	}
	return string(b)
}

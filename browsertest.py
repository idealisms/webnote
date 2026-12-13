"""Drives the real Webnote client in Chromium and Firefox with Playwright.

Usage:
  python browsertest.py http://localhost:8080
  python browsertest.py https://VERSION-dot-webnote-184120.uc.r.appspot.com \\
      --workspace webnote_smoketest

Needs Playwright (pip install playwright; playwright install chromium firefox),
which isn't in requirements-dev.txt.

For each workspace, each browser loads it from the home page's form, creates a
note, edits and saves it twice, reloads, loads the older revision from the
history list, and runs the collision check. A second tab then saves first, so
the first tab's save conflicts until it saves anyway. Then it closes its note
and saves, so the latest revision has the notes it started with (smoketest.py
only saves to a workspace whose latest revision is its own note). The browsers run one after
the other on the same workspaces, and each must see what the previous one left:
names are escaped the same way in every browser. Any alert or JavaScript error
fails the test.

Before that, run_ui() drives the note interactions (dragging, resizing,
colors, editing, copying, deleting, undo/redo, the mini notes, the filter,
keyboard shortcuts, and failed history requests and saves) on an empty
workspace, without saving.

Against anything but localhost, only workspaces whose names start with
webnote_smoketest are allowed, since the test saves to them.
"""

import argparse
import json
import sys
import time
import urllib.parse

from playwright.sync_api import sync_playwright

LOCAL_WORKSPACES = ['browser-test', 'Bogotá café', '日本 \U0001f600']
# run_ui() needs an empty workspace, which it never saves: this one locally,
# or the first --workspace name plus this suffix.
LOCAL_UI_WORKSPACE = 'browser-test-ui'
UI_SUFFIX = '_ui'
TEXT = ('browser test %s café ♥ 日本 \U0001f600 <b>bold</b> &amp; '
        '"double" \'single\' %%41\nsecond line')


def stored(text):
    """What the server stores for a note with TEXT: <b> becomes Markdown."""
    return text.replace('<b>bold</b>', '**bold**')


class BrowserTestError(Exception):
    pass


def check(condition, message):
    if not condition:
        raise BrowserTestError(message)
    print('    ok: %s' % message)


def wait_for_save(page):
    page.wait_for_function(
        "get('saveImg').className == 'controlsDisabled'"
        " && get('saveImg').dataset.state != 'saving'")


def edit_and_save(page, note_id, text):
    page.dblclick('#' + note_id)
    page.fill('#%stext' % note_id, text)
    # Clicking the background ends editing, which enables the save button.
    page.mouse.click(700, 550)
    page.wait_for_function("get('saveImg').className == 'controls'")
    page.click('#saveImg')
    wait_for_save(page)
    return page.evaluate('workspace.loadedTime')


def dialog_open(page, dialog_id):
    return page.evaluate('id => !!(get(id) && get(id).open)', dialog_id)


def note_texts(page):
    return sorted(page.evaluate('Object.values(workspace.notes).map(n => n.text)'))


def run(browser, base, name, previous):
    """Runs the client on one workspace. previous is the sorted note texts
    another browser left, or None. Returns the note texts this run left."""
    page = browser.new_page(timezone_id='Asia/Tokyo')  # Not the server's US/Eastern.
    problems = []
    def on_dialog(dialog):
        # Leaving with unsaved changes (the history note counts) asks first.
        if dialog.type == 'beforeunload':
            dialog.accept()
        else:
            problems.append('%s: %s' % (dialog.type, dialog.message))
            dialog.dismiss()
    page.on('dialog', on_dialog)
    page.on('pageerror', lambda e: problems.append('JavaScript error: %s' % e))

    page.goto(base + '/webnote/')
    check(page.evaluate("document.activeElement.id") == 'name', 'the home page focuses the name')
    page.fill('#name', name)
    page.press('#name', 'Enter')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == name, 'home page form opens the workspace')
    check(page.inner_text('#wsname') == name and page.title() == name,
          'the toolbar and the title show the name')
    # The links the client builds (escape(escape(myescape(name)))).
    page.goto(base + '/webnote/' + page.evaluate('escape(escape(myescape(workspace.name)))'))
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == name and page.title() == name,
          'so does the workspace\'s link')
    workspace_page = page.url

    start_texts = note_texts(page)
    if previous is not None:
        check(start_texts == previous, 'sees the notes the previous browser left')

    page.click('#newImg')
    note_id = page.evaluate("'note' + (workspace.nextNoteNum - 1)")
    run_id = '%s %s' % (browser.browser_type.name, time.strftime('%H%M%S'))
    first = TEXT % (run_id + ' first')
    first_time = edit_and_save(page, note_id, first)
    first_text = page.evaluate('workspace.notes[%r].text' % note_id)
    check(bool(first_time), 'first save returns a time (%s)' % first_time)

    page.reload()
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.notes[%r] && workspace.notes[%r].text' % (note_id, note_id))
          == stored(first_text), 'the note survives a reload, as Markdown')
    check(page.evaluate('workspace.loadedTime') == first_time,
          'the page shows the save time')
    icons = page.eval_on_selector_all(
        'link[rel~=icon], link[rel=apple-touch-icon], link[rel=manifest]', 'ls => ls.map(l => l.href)')
    responses = [page.request.get(href) for href in icons]
    check(len(icons) == 4 and all(r.status == 200 and r.body() for r in responses)
          and responses[-1].json()['icons'][0]['src'] == 'icon-192.png',
          'the favicons and the web manifest load')
    feed = page.request.get(page.evaluate("get('rsslink').href"))
    check(feed.status == 200 and '#%s</guid>' % note_id in feed.text()
          and page.evaluate('escape(escape(myescape(workspace.name)))') in feed.text(),
          'the RSS link opens this workspace\'s feed')

    # No pause: saves in the same second are separate revisions.
    second = TEXT % (run_id + ' second')
    second_time = edit_and_save(page, note_id, second)
    check(second_time > first_time, 'second save is newer')

    # The collision check (getrecent.py) must agree with the save time.
    page.evaluate('workspace.checkUpdated()')
    page.wait_for_timeout(1500)
    check(not dialog_open(page, 'collisionDialog'), 'no collision warning')

    # History: the reload icon lists revisions; load the older one.
    page.click('#reloadImg')
    page.wait_for_selector('select.loadfrm')
    options = page.eval_on_selector_all('select.loadfrm option', 'os => os.map(o => o.value)')
    check(options[:2] == [str(second_time), str(first_time)],
          'history lists both saves, newest first')
    labels = page.eval_on_selector_all('select.loadfrm option', 'os => os.map(o => o.text)')
    expected = page.evaluate(
        't => new Date(Math.round(t / 1e6) * 1000).toLocaleString(undefined, {'
        "weekday: 'short', year: 'numeric', month: 'short', day: 'numeric',"
        "hour: 'numeric', minute: '2-digit', second: '2-digit'})", first_time)
    check(labels[1] == expected, 'history shows times in the browser time zone (%r)' % labels[1])
    page.select_option('select.loadfrm', str(first_time))
    with page.expect_navigation():
        page.click('#historyDialog input[type=submit]')
    check('/webnote/load.py?' in page.url, 'the history form opens load.py')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == name, 'load.py opens the same workspace')
    check(page.evaluate('workspace.notes[%r] && workspace.notes[%r].text' % (note_id, note_id))
          == stored(first_text), 'load.py shows the older revision')

    # Clean up: close the note and save, back to the notes we started with.
    page.goto(workspace_page)
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.loadedTime') == second_time, 'reopens the latest revision')

    # Concurrent saves: another tab saves first, so this tab's save conflicts.
    other = browser.new_page(timezone_id='Asia/Tokyo')
    other.on('pageerror', lambda e: problems.append('JavaScript error: %s' % e))
    other.goto(workspace_page)
    other.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    third_time = edit_and_save(other, note_id, TEXT % (run_id + ' third'))
    third_text = other.evaluate('workspace.notes[%r].text' % note_id)
    page.dblclick('#' + note_id)
    page.fill('#%stext' % note_id, TEXT % (run_id + ' mine'))
    page.mouse.click(700, 550)
    mine_text = page.evaluate('workspace.notes[%r].text' % note_id)
    page.click('#saveImg')
    page.wait_for_selector('#conflictDialog[open]')
    check(page.evaluate('workspace.loadedTime') == second_time
          and page.evaluate('workspace.changed'), 'a save after another tab saved conflicts')
    newer = page.get_attribute('#conflictDialog a[target=_blank]', 'href')
    other.goto(urllib.parse.urljoin(page.url, newer))
    other.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(other.evaluate('workspace.notes[%r].text' % note_id) == stored(third_text),
          'the conflict links to the other tab\'s revision')
    other.close()
    page.locator('#conflictDialog').get_by_role(
        'button', name=page.evaluate('strings.CONFLICT_SAVE_ANYWAY'), exact=True).click()
    wait_for_save(page)
    check(page.evaluate('workspace.loadedTime') > third_time
          and not dialog_open(page, 'conflictDialog'), 'save anyway saves')
    page.reload()
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.notes[%r].text' % note_id) == stored(mine_text)
          and page.evaluate('workspace.numNotes') == len(start_texts) + 1,
          'and stores this tab\'s notes, without the warning')

    page.dblclick('#' + note_id)
    page.click('#%s svg.closeNote' % note_id)
    page.wait_for_function("get('saveImg').className == 'controls'")
    page.click('#saveImg')
    wait_for_save(page)
    page.reload()
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    end_texts = note_texts(page)
    check(end_texts == start_texts, 'cleanup leaves the notes it started with')

    check(not problems, 'no alerts or JavaScript errors%s' % (
        '' if not problems else ': %s' % problems))
    page.close()
    return end_texts


def note_box(page, note_id):
    """The note's position and size as the client stores them."""
    return page.evaluate(
        "id => { const s = get(id).style;"
        " return [parseInt(s.left), parseInt(s.top), parseInt(s.width), parseInt(s.height)]; }",
        note_id)


def mouse_drag(page, x, y, dx, dy, modifier=None):
    """Hovers (x, y) so the note picks its cursor, then drags by (dx, dy)."""
    page.mouse.move(x - 40, y - 40)
    page.mouse.move(x, y, steps=3)
    if modifier:
        page.keyboard.down(modifier)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=5)
    page.mouse.up()
    if modifier:
        page.keyboard.up(modifier)


def click_background(page):
    page.mouse.click(700, 550)


def undo(page):
    page.click('#undoImg')


def redo(page):
    page.click('#redoImg')


def dblclick_in_front(page, note_id):
    """Brings a note to the front with its mini note, then double clicks it
    away from the corner where selecting it shows its id."""
    page.click('#m' + note_id)
    box = page.locator('#' + note_id).bounding_box()
    page.mouse.dblclick(box['x'] + box['width'] - 20, box['y'] + box['height'] - 20)


def note_html(page, note_id):
    """A note's innerHTML without its copy button."""
    return page.evaluate("id => { const e = get(id).cloneNode(true);"
                         " e.querySelector('div.copyNote').remove(); return e.innerHTML; }",
                         note_id)


def new_note(page):
    page.click('#newImg')
    return page.evaluate("'note' + (workspace.nextNoteNum - 1)")


def run_ui(browser, base, name):
    """Drives the note interactions on an empty workspace, without saving:
    dragging, resizing, colors, editing, copying, deleting, undo/redo, wiki
    text, the mini notes, the filter, keyboard shortcuts, the save XML and the
    collision warning."""
    page = browser.new_page(viewport={'width': 1280, 'height': 800})
    problems = []
    dialogs = []  # (type, message) of every dialog
    def on_dialog(dialog):
        dialogs.append((dialog.type, dialog.message))
        if dialog.type == 'beforeunload':
            dialog.accept()
        else:
            dialog.dismiss()
    page.on('dialog', on_dialog)
    page.on('pageerror', lambda e: problems.append('JavaScript error: %s' % e))
    # Saves never reach the server: save_response says what they get.
    saves = []
    save_bodies = []
    save_response = {}
    def on_save(route):
        saves.append(route.request.url)
        save_bodies.append(route.request.post_data)
        if save_response:
            route.fulfill(**save_response)
        else:
            route.abort()
    page.route('**/save.py*', on_save)

    page.goto(base + '/webnote/')
    page.fill('#name', name)
    page.click('#openButton')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == name, 'the home page\'s Open button opens the workspace')
    if page.evaluate('workspace.numNotes'):
        raise BrowserTestError('workspace %r for the UI test must be empty' % name)

    # Create: a note, its mini note, and an undo entry.
    a = new_note(page)
    check(page.evaluate("!!get(%r) && !!get('m' + %r)" % (a, a)), 'new note has a mini note')
    check(page.evaluate("get('undoImg').className") == 'controls', 'creating a note can be undone')
    check(page.evaluate("get('saveImg').className") == 'controls', 'creating a note enables save')

    # Drag by the middle.
    x, y, w, h = note_box(page, a)
    box = page.locator('#' + a).bounding_box()
    mouse_drag(page, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, 60, 40)
    check(note_box(page, a) == [x + 60, y + 40, w, h], 'dragging moves the note')
    check(page.evaluate("get(%r).style.borderColor" % a) in ('rgb(0, 0, 0)', 'black', '#000'),
          'the border goes back to black after the drag')
    undo(page)
    check(note_box(page, a) == [x, y, w, h], 'undo puts the note back')
    redo(page)
    check(note_box(page, a) == [x + 60, y + 40, w, h], 'redo moves it again')

    # Resize from the bottom-right corner (inside the 3px border).
    x, y, w, h = note_box(page, a)
    box = page.locator('#' + a).bounding_box()
    mouse_drag(page, box['x'] + box['width'] - 2, box['y'] + box['height'] - 2, 30, 20)
    check(note_box(page, a) == [x, y, w + 30, h + 20], 'dragging the corner resizes the note')
    undo(page)
    check(note_box(page, a) == [x, y, w, h], 'undo restores the size')
    redo(page)
    check(note_box(page, a) == [x, y, w + 30, h + 20], 'redo resizes it again')

    # Colors: the swatches while editing, then the number keys.
    colors = page.evaluate('bgColors')
    page.dblclick('#' + a)
    page.locator('#%s div[title]' % a).nth(1).dispatch_event('mousedown')
    click_background(page)
    check(page.evaluate('workspace.notes[%r].bgColor.toString()' % a) == colors[1],
          'a swatch sets the color')
    check(page.evaluate("new Color(get('m' + %r).style.backgroundColor).toString()" % a)
          == colors[1], 'the mini note gets the color')
    undo(page)
    check(page.evaluate('workspace.notes[%r].bgColor.toString()' % a) == colors[0],
          'undo restores the color')
    redo(page)
    page.keyboard.press('3')
    check(page.evaluate('workspace.notes[%r].bgColor.toString()' % a) == colors[2],
          'a number key colors the top note')
    page.keyboard.press('1')

    # Text: Markdown, wiki headings, links and line breaks, the old HTML
    # tags, and nothing else as HTML (markdown.js); undo and redo.
    page.dblclick('#' + a)
    page.fill('#%stext' % a, '!!Heading\nsee http://example.com/x ok\n<b>bold</b> **md**\n'
                             '- item')
    click_background(page)
    check(note_html(page, a)
          == '<h2>Heading</h2>see <a href="http://example.com/x">http://example.com/x</a>'
             ' ok<br><strong>bold</strong> <strong>md</strong><br><ul><li>item</li></ul>',
          '!! makes a heading, URLs become links, Markdown and old tags render')
    undo(page)
    check(page.evaluate('workspace.notes[%r].text' % a) == '', 'undo restores the text')
    redo(page)
    check(page.evaluate('workspace.notes[%r].text' % a).startswith('!!Heading'),
          'redo restores the edit')

    # Copying: the button over the top-right corner shows while the mouse is
    # over the note, and it and Ctrl+C copy the Markdown and the HTML. The
    # clipboard is stubbed, since reading it back needs permissions.
    page.evaluate("""() => {
      window.copies = [];
      navigator.clipboard.write = async items => {
        const copy = {};
        for (const type of items[0].types)
          copy[type] = await (await items[0].getType(type)).text();
        copies.push(copy);
      };
    }""")
    copies = lambda: page.evaluate('copies')
    button = page.locator('#%s div.copyNote button' % a)
    page.mouse.click(700, 550)
    check(not button.is_visible(), 'the copy button is hidden')
    box = page.locator('#' + a).bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
    check(button.is_visible(), 'it shows while the mouse is over the note')
    bbox = button.bounding_box()
    check(box['x'] + box['width'] - 20 - 8 <= bbox['x']
          and bbox['x'] + bbox['width'] <= box['x'] + box['width'] - 3 - 5
          and box['y'] + 3 + 5 <= bbox['y'] <= box['y'] + 8,
          'in the top-right corner, inside the border and padding')
    x, y, w, h = note_box(page, a)
    button.dblclick()
    check(page.evaluate('workspace.edit') == '' and note_box(page, a) == [x, y, w, h],
          'clicking it doesn\'t edit or move the note')
    page.wait_for_function('copies.length == 2')
    text = page.evaluate('workspace.notes[%r].text' % a)
    check(copies()[0] == {'text/plain': text,
                          'text/html': page.evaluate('workspace.notes[%r].getHTML()' % a)},
          'it copies the Markdown as text and the note as HTML')
    check(page.evaluate("get(%r).querySelector('div.copyNote button').className" % a)
          == 'copied', 'and shows that it did')
    page.wait_for_timeout(1100)
    check(page.evaluate("get(%r).querySelector('div.copyNote button').className" % a) == '',
          'for a second')
    click_background(page)
    page.keyboard.press('Control+c')
    page.wait_for_function('copies.length == 3')
    check(copies()[2]['text/plain'] == text, 'Ctrl+C copies the top note')
    page.dblclick('#' + a)
    page.keyboard.press('Control+c')
    page.wait_for_timeout(100)
    check(len(copies()) == 3, 'but not while it is edited')
    click_background(page)

    # Two notes: z-order, the mini notes, keyboard selection and moves.
    b = new_note(page)
    top = lambda: page.evaluate('workspace.topId')
    check(top() == b, 'a new note is on top')
    page.click('#m' + a)
    check(top() == a, 'clicking a mini note brings its note to the front')
    page.keyboard.press('n')
    check(top() == b, 'N selects the next note')
    page.keyboard.press('p')
    check(top() == a, 'P selects the previous note')
    x, y, w, h = note_box(page, a)
    page.keyboard.press('ArrowRight')
    page.keyboard.press('ArrowDown')
    check(note_box(page, a) == [x + 8, y + 8, w, h], 'arrow keys move the top note')

    # Alt + right click sends a note to the back. Selecting a note (P above)
    # shows its id over its corner for 500 ms; wait for that to go.
    page.wait_for_timeout(600)
    box = page.locator('#' + a).bounding_box()
    page.mouse.move(box['x'] + 20, box['y'] + 20)
    page.keyboard.down('Alt')
    page.mouse.down(button='right')
    page.mouse.up(button='right')
    page.keyboard.up('Alt')
    check(page.evaluate('parseInt(get(%r).style.zIndex) < parseInt(get(%r).style.zIndex)' % (a, b)),
          'alt + right click sends the note to the back')

    # Ctrl + drag moves every note of the same color.
    page.evaluate('workspace.notes[%r].setColor(bgColors[0])' % b)
    a_box, b_box = note_box(page, a), note_box(page, b)
    box = page.locator('#' + b).bounding_box()
    mouse_drag(page, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, -20, 30, 'Control')
    check(note_box(page, a)[:2] == [a_box[0] - 20, a_box[1] + 30]
          and note_box(page, b)[:2] == [b_box[0] - 20, b_box[1] + 30],
          'ctrl + drag moves the notes of the same color')

    # Filter: notes that don't match fade out.
    page.fill('#textfilter', 'Heading')
    page.press('#textfilter', 'Enter')
    check(page.evaluate("[get(%r).className, get(%r).className]" % (a, b)) == ['note', 'noteHide'],
          'the filter fades notes that don\'t match')
    check(page.evaluate("get('m' + %r).className" % b) == 'mininote noteHide',
          'and their mini notes')
    page.fill('#textfilter', '')
    page.press('#textfilter', 'Enter')
    check(page.evaluate("get(%r).className" % b) == 'note', 'an empty filter shows every note')

    # The save XML has what the page shows.
    page.evaluate('workspace.notes[%r].setColor(bgColors[4])' % b)
    xml = page.evaluate('workspace.toString()')
    x, y, w, h = note_box(page, a)
    expected = ("<note noteid='%s' bgcolor='%s' xposition='%d' yposition='%d' height='%d' width='%d'"
                % (a, colors[0], x, y, h, w))
    check(expected in xml, 'the save XML has the position, size and color')
    check(page.evaluate('escape(workspace.notes[%r].text)' % a) in xml, 'and the escaped text')
    check(("name='%s'" % page.evaluate('myescape(workspace.name)')) in xml, 'and the escaped name')

    # Delete with the close icon; undo brings the note back with its text.
    page.evaluate('workspace.notes[%r].setText("kept text")' % b)
    dblclick_in_front(page, b)
    page.click('#%s svg.closeNote' % b)
    check(page.evaluate("!get(%r) && !get('m' + %r) && !(%r in workspace.notes)" % (b, b, b)),
          'the close icon deletes the note')
    undo(page)
    check(page.evaluate('workspace.notes[%r] && workspace.notes[%r].text' % (b, b)) == 'kept text',
          'undo brings it back with its text')
    redo(page)
    check(page.evaluate('!(%r in workspace.notes)' % b), 'redo deletes it again')

    # URLs become links wherever they start a word, and the text around them
    # stays.
    for text, html in [
        ('see https://example.com/s ok', 'see <a href="https://example.com/s">https://example.com/s</a> ok'),
        ('http://example.com/start', '<a href="http://example.com/start">http://example.com/start</a>'),
        ('!title\nhttp://example.com/a?x=1#top end',
         '<h3>title</h3><a href="http://example.com/a?x=1#top">http://example.com/a?x=1#top</a> end'),
        ('a\tftp://example.com/f', 'a\t<a href="ftp://example.com/f">ftp://example.com/f</a>'),
        ('nohttp://example.com mailto:x@example.com', 'nohttp://example.com mailto:x@example.com'),
    ]:
        page.evaluate('t => workspace.notes[%r].setText(t)' % a, text)
        check(note_html(page, a) == html, 'links in %r' % text)

    # Only the note being edited lets its text be selected, and images in
    # notes can't be dragged out.
    selectable = ("(id => !get(id).dispatchEvent(new Event('selectstart',"
                  " {bubbles: true, cancelable: true})))")
    check(page.evaluate(selectable, a), 'a note blocks text selection')
    dblclick_in_front(page, a)
    check(not page.evaluate(selectable, a + 'text'), 'except while it is edited')
    click_background(page)
    page.evaluate("workspace.notes[%r].setText('![i](' + new URL('images/new.gif', location.href) + ')')" % a)
    check(page.evaluate("!document.querySelector('#%s img').dispatchEvent(new MouseEvent("
                        "'mousedown', {bubbles: true, cancelable: true}))" % a),
          'an image in a note can\'t be dragged')

    # A note that holds HTML shows it as text, and doesn't run it.
    html = '<b>b</b><img src=x onerror="window.ran=1"><script>window.ran=1</script>'
    page.evaluate('([id, text]) => workspace.notes[id].setText(text)', [a, html])
    check(page.evaluate('get(%r).textContent' % a) == html, 'HTML in a note shows as text')
    page.wait_for_timeout(100)
    check(not page.evaluate('window.ran'), 'and doesn\'t run')

    # The edit box shows character references decoded (setText stores
    # characters 160-255 as &#nnn;), and only those: tags stay text.
    page.evaluate('workspace.notes[%r].setText("caf\u00e9 &amp; <b>x</b></textarea>")' % a)
    check(page.evaluate('workspace.notes[%r].text' % a) == 'caf&#233; &amp; <b>x</b></textarea>',
          'setText stores characters 160-255 as references')
    dblclick_in_front(page, a)
    check(page.evaluate('get(%r).value' % (a + 'text')) == 'caf\u00e9 &amp; <b>x</b></textarea>',
          'the edit box decodes them, and only them in a note that holds HTML')
    click_background(page)
    check(page.evaluate('workspace.notes[%r].text' % a) == 'caf&#233; &amp; <b>x</b></textarea>',
          'and saves what it shows')
    page.evaluate('workspace.notes[%r].setText("caf\u00e9 &amp; <b>x</b> <y>")' % a)
    dblclick_in_front(page, a)
    check(page.evaluate('get(%r).value' % (a + 'text')) == 'caf\u00e9 & <b>x</b> <y>',
          'it decodes all of them in other notes')
    click_background(page)

    # The history note: the list, and the older and newer links.
    times = [str(1700000000000000 + i * 1000000) for i in range(12, 0, -1)]
    offsets = []
    def on_getdates(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        offsets.append(int(query['offset'][0]))
        route.fulfill(body='|'.join(times[offsets[-1]:offsets[-1] + 11]))
    page.route('**/getdates.py*', on_getdates)
    num_notes = page.evaluate('workspace.numNotes')
    save_xml = page.evaluate('workspace.toString()')
    page.click('#reloadImg')
    page.wait_for_selector('#historyDialog select.loadfrm')
    check(page.eval_on_selector_all('#historyDialog option', 'os => os.map(o => o.value)')
          == times[:10], 'the history dialog lists the first 10 times')
    check(page.evaluate("get('historyDialog').matches(':modal')"), 'and is modal')
    check(page.evaluate("get('historyDialog').querySelector('input[name=name]').value"
                        " == myescape(workspace.name)"), 'with the escaped name')
    check(page.locator('#historyDialog a.fakelink').all_text_contents()
          == [page.evaluate('strings.LOADVERSIONS_OLDER')], 'and only an older link')
    check(page.evaluate('workspace.numNotes') == num_notes
          and page.evaluate('workspace.toString()') == save_xml,
          'the history isn\'t a note, so saving doesn\'t store it')
    page.click('#historyDialog a.fakelink')
    page.wait_for_function("get('historyDialog').querySelectorAll('option').length == 2")
    check(offsets == [0, 10] and page.locator('#historyDialog a.fakelink').all_text_contents()
          == [page.evaluate('strings.LOADVERSIONS_NEWER')], 'older shows the rest, with a newer link')
    check(page.evaluate("document.querySelectorAll('[onclick], [onmousedown], [ondblclick],"
                        " [onkeydown], [onchange], [onload]').length") == 0,
          'no inline event handlers')
    page.keyboard.press('Escape')
    page.wait_for_function("!get('historyDialog').open")
    check(page.evaluate('workspace.numNotes') == num_notes, 'Esc closes the history')

    # A failed getdates.py says so, and retrying lists the times.
    page.unroute('**/getdates.py*')
    page.route('**/getdates.py*', lambda route: route.fulfill(status=500, body='error'))
    page.click('#reloadImg')
    retry = page.locator('#historyDialog').get_by_role(
        'button', name=page.evaluate('strings.LOADVERSIONS_RETRY'), exact=True)
    retry.wait_for()
    check(page.evaluate("get('historyDialog').textContent.includes(strings.LOADVERSIONS_ERROR)"),
          'a failed history request shows an error and a retry button')
    page.unroute('**/getdates.py*')
    page.route('**/getdates.py*', on_getdates)
    retry.click()
    page.wait_for_selector('#historyDialog select.loadfrm')
    check(True, 'retrying lists the times')
    page.locator('#historyDialog').get_by_role(
        'button', name=page.evaluate('strings.DIALOG_CLOSE'), exact=True).click()
    check(not dialog_open(page, 'historyDialog'), 'the close button closes the history')

    # A failed save says so, and the workspace stays unsaved.
    alert = page.evaluate('strings.SAVE_STATUS_ERROR')
    server_alert = page.evaluate('strings.SAVE_SERVER_ERROR.replace("$1", adminEmail)')
    too_large = page.evaluate('strings.SAVE_TOO_LARGE')
    for response, message, what in [
            ({'status': 500, 'body': 'error'}, server_alert, 'a 500'),
            ({'status': 413, 'content_type': 'text/xml',
              'body': '<return><status value="toolarge"/></return>'}, too_large, 'a 413'),
            ({}, alert, 'a network error'),
            ({'status': 200, 'content_type': 'text/xml',
              'body': '<?xml version="1.0"?><status value="error"/>'}, server_alert,
             'an error from the server')]:
        save_response.clear()
        save_response.update(response)
        del dialogs[:]
        page.click('#saveImg')
        page.wait_for_function("get('saveImg').dataset.state != 'saving'")
        check(dialogs == [('alert', message)]
              and page.evaluate("get('saveImg').className") == 'controls'
              and page.evaluate('workspace.changed'),
              'a save that gets %s alerts and stays unsaved' % what)
    del dialogs[:]

    # Unsaved changes ask before leaving.
    check(bool(page.evaluate('winBeforeUnload()')), 'unsaved changes warn before leaving')

    # Collision warning: getrecent.py reports a newer save.
    newer = page.evaluate('workspace.loadedTime') + 1
    page.route('**/getrecent.py*', lambda route: route.fulfill(body=str(newer)))
    num_notes = page.evaluate('workspace.numNotes')
    page.focus('#textfilter')
    page.evaluate('workspace.checkUpdated()')
    page.wait_for_selector('#collisionDialog[open]')
    check(page.evaluate('document.activeElement.id') == 'textfilter',
          'the banner leaves the focus where it was')
    check(not page.evaluate("get('collisionDialog').matches(':modal')")
          and page.evaluate('workspace.numNotes') == num_notes,
          'a newer save on the server shows the collision banner, not modal and not a note')
    check(page.get_attribute('#collisionDialog a[target=_blank]', 'href')
          == page.evaluate('escape(escape(myescape(workspace.name)))'),
          'the banner links to the workspace')

    # A save conflict replaces it, until the user saves anyway.
    loaded = page.evaluate('workspace.loadedTime')
    save_response.clear()
    save_response.update(status=409, content_type='text/xml',
                         body='<return><status value="conflict" update="%d"/></return>' % newer)
    page.click('#saveImg')
    page.wait_for_selector('#conflictDialog[open]')
    client = page.evaluate('workspace.clientVersion')
    check(saves[-1].endswith('save.py?epoch=1&loaded=%d&client=%d' % (loaded, client))
          and not dialog_open(page, 'collisionDialog')
          and page.evaluate('strings.COLLISION_WARNING') not in save_bodies[-1],
          'a save sends loadedTime, the banner isn\'t saved, and a conflict replaces it')
    check(page.evaluate("get('conflictDialog').matches(':modal')"), 'the conflict is modal')
    check(page.get_attribute('#conflictDialog a[target=_blank]', 'href')
          == 'load.py?name=%s&time=%d' % (page.evaluate('escape(myescape(workspace.name))'), newer),
          'the conflict links to the newer revision')
    page.keyboard.press('Alt+S')
    page.wait_for_timeout(300)
    check(len(saves) == 5, 'Alt+S does nothing while the conflict is shown')
    conflict_button = lambda text: page.locator('#conflictDialog').get_by_role(
        'button', name=page.evaluate('strings.' + text), exact=True)
    conflict_button('CONFLICT_KEEP_EDITING').click()
    check(not dialog_open(page, 'conflictDialog')
          and page.evaluate("get('saveImg').className") == 'controls',
          'keep editing closes it, and the workspace stays unsaved')
    page.click('#saveImg')
    page.wait_for_selector('#conflictDialog[open]')
    check(len(saves) == 6 and page.locator('#conflictDialog').count() == 1
          and not dialog_open(page, 'collisionDialog'),
          'saving again still conflicts, without the banner for the same save')
    page.keyboard.press('Escape')
    page.wait_for_function("!get('conflictDialog').open")
    check(True, 'Esc closes it too')
    page.click('#saveImg')
    page.wait_for_selector('#conflictDialog[open]')
    save_response.update(status=200, body='<return><status value="ok" update="%d"/></return>'
                         % (newer + 1))
    page.evaluate("""() => {
        window.saveStates = [];
        new MutationObserver(() => saveStates.push(get('saveImg').dataset.state))
            .observe(get('saveImg'), {attributes: true, attributeFilter: ['data-state']});
    }""")
    conflict_button('CONFLICT_SAVE_ANYWAY').click()
    wait_for_save(page)
    page.wait_for_function("get('saveImg').dataset.state == ''")
    check(page.evaluate('saveStates') == ['saving', 'saved', ''],
          'the save icon animates, shows a check, then goes back')
    check(saves[-1].endswith('&loaded=%d&client=%d' % (newer, client)) and "noteid='conflict'" not in save_bodies[-1]
          and page.evaluate('workspace.loadedTime') == newer + 1
          and not dialog_open(page, 'conflictDialog'),
          'save anyway saves from the newer revision, without the warning note')
    # Loading their version leaves without asking.
    save_response.update(status=409, body='<return><status value="conflict" update="%d"/></return>'
                         % (newer + 2))
    page.click('#newImg')
    page.click('#saveImg')
    page.wait_for_selector('#conflictDialog[open]')
    del dialogs[:]
    with page.expect_navigation():
        conflict_button('CONFLICT_RELOAD').click()
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(not dialogs and page.evaluate('workspace.name') == name,
          'loading their version opens the workspace without asking')
    page.click('#newImg')

    # An uncaught error goes to the error beacon, without the page's URL.
    # The beacon is answered here, so test errors don't reach the logs.
    page.route('**/webnote/jserror', lambda route: route.fulfill(status=204))
    with page.expect_event('pageerror'), page.expect_request('**/webnote/jserror') as beacon:
        page.add_script_tag(content="setTimeout(() => { throw new Error('browsertest error'); });")
    report = json.loads(beacon.value.post_data)
    module_url = page.evaluate(
        "JSON.parse(document.querySelector('script[type=importmap]').text).imports['./webnote.js']")
    version = urllib.parse.parse_qs(urllib.parse.urlsplit(module_url).query).get('v', [''])[0]
    # Chromium gives an injected script no source; Firefox gives the page's
    # URL with " line N > injectedScript".
    source_ok = report['source'] in ('', 'page') or report['source'].startswith('page ')
    check(report['message'] == 'Error: browsertest error' and source_ok
          and report['version'] == version
          and urllib.parse.urlsplit(page.url).path not in beacon.value.post_data,
          'an uncaught error is reported, without the page URL (%r)' % report)
    problems[:] = [p for p in problems if 'browsertest error' not in p]

    # A newer client version on the server: a banner, and a reload once the
    # tab is hidden with nothing unsaved (visibility is faked).
    page.unroute('**/getrecent.py*')
    recent_urls = []
    def on_recent(route):
        recent_urls.append(route.request.url)
        route.fulfill(body=str(page_loaded), headers={'X-Webnote-Client': str(client + 1)})
    page_loaded = page.evaluate('workspace.loadedTime')
    page.route('**/getrecent.py*', on_recent)
    page.evaluate('window.notReloaded = true; workspace.checkUpdated()')
    page.wait_for_selector('#updatedDialog[open]')
    check(recent_urls[-1].endswith('&epoch=1&client=%d' % client) and client >= 2,
          'the page sends its client version')
    check(not page.evaluate("get('updatedDialog').matches(':modal')")
          and not dialog_open(page, 'collisionDialog')
          and page.locator('#updatedDialog').get_by_role(
              'button', name=page.evaluate('strings.UPDATED_RELOAD'), exact=True).count() == 1,
          'a newer client version shows a banner with a reload button')
    set_visibility = """state => {
        Object.defineProperty(document, 'visibilityState', {value: state, configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }"""
    page.evaluate(set_visibility, 'hidden')
    page.wait_for_timeout(300)
    check(page.evaluate('window.notReloaded === true'),
          'a hidden page with unsaved changes doesn\'t reload')
    page.evaluate(set_visibility, 'visible')
    page.wait_for_timeout(300)
    check(page.evaluate('window.notReloaded === true') and dialog_open(page, 'updatedDialog'),
          'nor does a visible one')
    page.evaluate('workspace.changed = false')
    del dialogs[:]
    with page.expect_navigation():
        page.evaluate(set_visibility, 'hidden')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(not dialogs and page.evaluate('workspace.name') == name
          and not page.evaluate('workspace.needsReload') and not dialog_open(page, 'updatedDialog'),
          'with nothing unsaved, hiding the tab reloads it without asking')
    page.unroute('**/getrecent.py*')
    page.click('#newImg')

    check(len(saves) == 9, 'only the failed and conflicting saves were tried')
    check(not dialogs and not problems, 'no other alerts or JavaScript errors%s' % (
        '' if not (dialogs or problems) else ': %s' % (dialogs + problems)))
    page.goto(base + '/webnote/')
    check([d[0] for d in dialogs] == ['beforeunload'],
          'leaving with unsaved changes asks first')
    page.click('text=try the sample workspace')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == 'Sample Workspace', 'the home page opens the sample')
    check(not problems, 'no JavaScript errors on the home page or the sample%s' % (
        '' if not problems else ': %s' % problems))
    page.close()


def run_home(browser, base, name):
    """The home page: the form, the recent list, the sections, the old FAQ
    and hints URLs, the media and the footer. Opens name, without saving."""
    page = browser.new_page()
    problems = []
    page.on('pageerror', lambda e: problems.append('JavaScript error: %s' % e))
    page.goto(base + '/webnote/')
    check(page.is_hidden('#recent'), 'a new browser has no recent list')
    check(page.eval_on_selector('#name', 'e => e.name == "fakeName" && e.autocomplete != "off"'),
          'the name box keeps the old page\'s autocomplete entries')
    page.click('#openButton')
    page.wait_for_timeout(300)
    check(urllib.parse.urlsplit(page.url).path == '/webnote/', 'an empty name stays on the home page')

    page.fill('#name', name)
    page.press('#name', 'Enter')
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    page.goto(base + '/webnote/')
    links = page.locator('#recent li a')
    check(page.is_visible('#recent') and links.all_inner_texts() == [name],
          'the recent list has the opened workspace')
    links.first.click()
    page.wait_for_function("typeof workspace != 'undefined' && workspace.name")
    check(page.evaluate('workspace.name') == name, 'its link opens it')
    page.goto(base + '/webnote/')
    page.click('#recent li button')
    check(page.is_hidden('#recent'), 'removing it empties and hides the list')
    page.reload()
    check(page.is_hidden('#recent'), 'and it stays removed')

    check(page.locator('details').count() == 6 and not any(page.eval_on_selector_all('details', 'ds => ds.map(d => d.open)')),
          'the sections start closed')
    page.click('#tips summary')
    check(page.eval_on_selector('#tips', 'd => d.open') and page.is_visible('#tips h3'),
          'a section opens')
    page.click('#tips summary')
    check(not page.eval_on_selector('#tips', 'd => d.open'), 'and closes')
    page.goto(base + '/webnote/#privacy')
    check(page.eval_on_selector('#privacy', 'd => d.open'), '/webnote/#privacy opens that section')
    page.evaluate("location.hash = 'saving'")
    page.wait_for_function("document.getElementById('saving').open")
    check(True, 'changing the hash opens that section')
    for old, section in [('FAQ.html', 'questions'), ('hints.html', 'tips')]:
        page.goto(base + '/webnote/' + old)
        check(urllib.parse.urlsplit(page.url).fragment == section
              and page.eval_on_selector('#' + section, 'd => d.open'),
              '/webnote/%s goes to the %s section' % (old, section))

    page.click('#about summary')
    page.click('#using summary')
    page.wait_for_function("document.querySelector('#about img').complete")
    check(page.eval_on_selector('#about img', 'i => i.naturalWidth') == 960, 'the screenshot loads')
    page.wait_for_function("document.querySelector('#using video').readyState >= 1")
    check(page.eval_on_selector('#using video', 'v => v.videoWidth') == 960, 'the screencast loads')
    hrefs = page.eval_on_selector_all('footer a', 'as => as.map(a => a.href)')
    check(hrefs == ['mailto:webnote@ponderer.org', 'https://github.com/idealisms/webnote',
                    'https://github.com/idealisms/webnote/issues',
                    'https://laserpuzzle.ponderer.org/'], 'the footer links')
    check(not problems, 'no JavaScript errors on the home page%s' % (
        '' if not problems else ': %s' % problems))
    page.close()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('base_url')
    parser.add_argument('--browser', action='append', choices=['chromium', 'firefox'])
    parser.add_argument('--workspace', action='append',
                        help='workspace to save to (default: a few test names, local only)')
    args = parser.parse_args()
    base = args.base_url.rstrip('/')
    local = urllib.parse.urlsplit(base).hostname in ('localhost', '127.0.0.1')
    names = args.workspace or (LOCAL_WORKSPACES if local else None)
    if not names:
        parser.error('--workspace is required unless testing localhost')
    if not local and not all(n.startswith('webnote_smoketest') for n in names):
        parser.error('only webnote_smoketest workspaces outside localhost')

    try:
        with sync_playwright() as p:
            previous = {}
            for browser_name in args.browser or ['chromium', 'firefox']:
                browser = getattr(p, browser_name).launch()
                ui_name = LOCAL_UI_WORKSPACE if not args.workspace else names[0] + UI_SUFFIX
                print('%s: note interactions on %r' % (browser_name, ui_name))
                run_ui(browser, base, ui_name)
                print('%s: home page' % browser_name)
                run_home(browser, base, ui_name)
                for name in names:
                    print('%s: workspace %r' % (browser_name, name))
                    previous[name] = run(browser, base, name, previous.get(name))
                browser.close()
    except BrowserTestError as e:
        print('FAILED: %s' % e)
        return 1
    print('PASSED')
    return 0


if __name__ == '__main__':
    sys.exit(main())

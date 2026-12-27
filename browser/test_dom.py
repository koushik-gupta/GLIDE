"""Run with a local Chrome installation and Playwright. No live website traffic."""
from pathlib import Path
import shutil



def main():
    from playwright.sync_api import sync_playwright
    source = Path(__file__).with_name("dom.js").read_text()
    with sync_playwright() as api:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        browser = api.chromium.launch(executable_path=binary)
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
          <h1>Testing</h1>
          <ytd-video-renderer><a id="video-title" href="/watch?v=abcdefghijk">Title</a></ytd-video-renderer>
        """))
        page.goto("https://www.youtube.com/results?search_query=glide")
        page.bring_to_front()
        page.evaluate("() => { window.observe = " + source + " }")
        read = "observe('candidate', 'glide')"
        assert page.evaluate(read) == {"video": "abcdefghijk", "title": "Title"}
        assert "Testing" in page.evaluate("observe('outline')")["summary"]
        assert page.evaluate("observe('candidate','different')") is None
        assert page.evaluate("observe('highlight','glide')")["video"] == "abcdefghijk"
        assert page.evaluate("""() => {
          const pending = observe('candidate', 'glide');
          document.querySelector('a').href='/watch?v=zzzzzzzzzzz';
          return pending;
        }""") is None
        page.evaluate("document.body.insertAdjacentHTML('beforeend','<div style=\"position:fixed;inset:0\"></div>')")
        assert page.evaluate(read) is None
        page.evaluate("document.querySelector('div').remove(); document.querySelector('a').href='https://example.org/watch?v=abcdefghijk'")
        assert page.evaluate(read) is None
        page.evaluate("document.body.insertAdjacentHTML('beforeend','<input type=password>')")
        assert page.evaluate("observe('outline')") is None
        browser.close()


if __name__ == "__main__":
    main()

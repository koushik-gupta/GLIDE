# GLIDE 5.0–5.1 · Local desktop tools

On Windows, use the [combined session setup](24_UNIFIED_AND_GROQ.md). Rebuild the engine once for extended displays. No new keys are required. If the engine was built in build-windows, run

~~~powershell
cmake --build build-windows --config Release --target gestureflow_core --parallel
.\.venv\Scripts\python.exe tools/glide.py --enable-cursor --assistant --liquid --engine build-windows\bin\Release\gestureflow_core.exe
~~~

1. Open the glider and focus the panel. Press **Ctrl+Shift+G** to arm GLIDE. Physical mouse movement can disarm the native gate.
2. Say **Hey Glide**, wait for the mint waveform under the minimized logo (white dots mean the microphone is starting) and speak one request. You can also press **A** or type in the panel and press Enter.
3. While armed, approved app launches (except VS Code), focus changes, known folders, fixed sites and ordinary Google and YouTube searches run automatically. VS Code launches and potentially private searches require review. Open the logo to check the exact operation. **Y** confirms once within 15 seconds. **X** cancels. Enter cannot approve a tool. A hidden Qt panel cannot approve an action. Voice cannot approve it either.
4. Wait for the result. **Ctrl+Shift+Q** remains the emergency stop. Cancellation can prevent a pending dispatch. It cannot undo a launch or search already handed to Windows.

| Example | What GLIDE does |
| --- | --- |
| Open Notepad | Requests the Windows executable |
| Switch to VS Code | Looks for an existing window and checks foreground focus |
| Open my Downloads folder | Asks File Explorer to show the Windows known folder |
| Visit GitHub | Requests a fixed HTTPS homepage |
| Open YouTube and search for jazz | Opens one encoded search URL in the supported default browser |
| Search Google for C++ tutorials | Sends the search to Google through the browser |

Supported applications include Notepad, Calculator, File Explorer, Edge, Chrome, Firefox, VS Code and the supported default browser. Launches use system installations. GLIDE can also focus a running standard per-user VS Code installation. Windows can refuse foreground changes. Browser selection uses the Windows HTTPS association for Edge, Chrome or Firefox. Custom install locations, redirected network folders and other browsers may be unavailable.

Known folders include Desktop, Documents, Downloads, Pictures, Music and Videos. Website shortcuts include Google, YouTube, GitHub, Stack Overflow and Wikipedia. Searches support Google and YouTube. Search text is limited to 150 printable characters. The privacy check uses patterns such as personal wording, many digits and unusual punctuation. It can miss sensitive text. Keep confidential information out of search requests. Searches can appear in browser history and go to the selected provider. A visible browser window does not establish that a page loaded successfully. GLIDE does not read results, choose videos or click links in this phase.

## Authorization boundary

The local parser handles common English phrases and returns one validated plan. The local registry fixes tool names, apps, known folders and sites. A search supplies only an encoded query value. The runner accepts one job at a time, checks the current session and native epoch before dispatch and times out after four seconds. A timed-out job cannot build up a backlog. Launches are never automatically retried.

There are no agent tools to delete or edit files, send messages, make purchases, run shell commands, type arbitrary text or open user-supplied paths or URLs. Pressing Y cannot enable them. A conservative local filter can also reject harmless queries containing sensitive words. This heuristic cannot understand every paraphrase. The restricted set of executable operations is the primary safeguard.

Ordinary unrecognized questions still follow the existing Enter-to-send Groq review when configured. The model may propose existing pointer or media commands for a separate confirmation. It cannot select new tools or supply executable arguments. Check transcripts before sharing text. Spoken answers use the existing Windows voice unless --no-speech is set.

The agent does not inspect buttons in third-party apps. Existing direct commands like “click” and pinches can still activate whatever is under the pointer, including Send or Delete. Pause tracking with Ctrl+Shift+G before handling sensitive screens. Windows, installed apps, browser profiles and their extensions remain trusted on this device.

## Recovery and verification

The combined desktop session tolerates up to 1,500 ms between microphone callbacks. A detected audio gap resets input and invalidates pending work. A stall triggers a voice restart with a fresh stream and recognizers. Recovery waits for seven quiet frames. After two retries for repeated failures, voice goes offline. Head and hand input and typed requests remain available. Restart to retry voice. The standalone voice benchmark retains its original threshold.

Run the same device-independent tests as CI with

~~~powershell
.\.venv\Scripts\python.exe -m pytest ai/tests/test_agent_tools.py ai/tests/test_island.py ai/tests/test_freeform.py ai/tests/test_voice_preview.py -q
~~~

For a live check, say Open Notepad and check that it opens once without approval. Try Open VS Code and cancel with X. Test a YouTube search, an expired proposal and a pause before approval. Use a dummy phrase such as “send a message” to check the local refusal. No real message recipient or file is needed.

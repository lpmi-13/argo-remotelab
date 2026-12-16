async (page) => {
  const baseURL = await page.evaluate(() => location.origin);
  const catalog = await page.evaluate(async () => {
    const response = await fetch('/coach/learning/api/catalog');
    if (!response.ok) throw new Error(`catalog returned ${response.status}`);
    const data = await response.json();
    return data.scenarios.map(({id, level, fix_surface: surface}) => [id, level, surface]);
  });
  const selection = await page.evaluate(() => Object.fromEntries(new URL(location.href).searchParams));
  const environment = selection.environment || 'prod';
  const autoplay = selection.autoplay === '1';
  if (!['prod', 'staging'].includes(environment)) throw new Error(`Unknown environment ${environment}`);
  const scenarios = catalog.filter(([id, level]) =>
    (!selection.scenario || selection.scenario === id) &&
    (!selection.level || Number(selection.level) === level));
  if (!scenarios.length) throw new Error(`No missions match ${JSON.stringify(selection)}`);
  const results = [];
  await page.evaluate(() => sessionStorage.setItem('argo-coach:demo-matrix-results', '[]'));
  for (const [scenario, level, surface] of scenarios) {
    const observations = [];
    const dialogs = [];
    const acceptDialog = dialog => {
      dialogs.push({type: dialog.type(), url: page.url()});
      dialog.accept().catch(() => {});
    };
    page.on('dialog', acceptDialog);
    let gitSourceSeen = false;
    let gitCommit = '';
    let outcome = 'timed out';
    try {
      await page.goto(baseURL + '/', {waitUntil: 'domcontentloaded'});
      await page.locator(`#scenario option[value="${scenario}"]`).waitFor({state: 'attached'});
      await page.locator('#scenario').selectOption(scenario);
      await page.locator('#environment').selectOption(environment);
      await page.locator('#start').click();
      const launch = await page.waitForFunction(() => {
        const root = document.querySelector('#argocd-coach-host')?.shadowRoot;
        const button = root?.querySelector('[data-action="begin"]');
        const error = root?.querySelector('.message.error')?.textContent ||
          document.querySelector('#status.error')?.textContent ||
          document.querySelector('#return:not([hidden])')?.parentElement?.querySelector('#status')?.textContent;
        if (error) return {error};
        if (button && !button.disabled) return {begin: true};
        if (root?.querySelector('[data-action="stop"], #debrief-title')) return {alreadyStarted: true};
        return false;
      }, null, {timeout: 600000});
      const launchState = await launch.jsonValue();
      if (launchState.error) throw new Error(`launch failed: ${launchState.error.slice(0, 180)}`);
      if (launchState.begin && !autoplay) await page.locator('#argocd-coach-host [data-action="begin"]').click();
      for (let turn = 0; turn < 600; turn += 1) {
        let state;
        try {
          state = await page.evaluate(async () => {
            const handoff = JSON.parse(sessionStorage.getItem('argo-coach:handoff') || 'null');
            const root = document.querySelector('#argocd-coach-host')?.shadowRoot;
            const response = await fetch(`/coach/learning/api/sessions/${handoff.session}`, {
              headers: {Authorization: `Bearer ${handoff.token}`},
            });
            if (!response.ok) throw new Error(`session returned ${response.status}`);
            const session = await response.json();
            const runResponse = await fetch(`/coach/learning/api/runs/${handoff.run}`);
            if (!runResponse.ok) throw new Error(`run returned ${runResponse.status}`);
            const run = await runResponse.json();
            const advance = root?.querySelector('[data-action="advance"]');
            return {
              url: location.href,
              check: session.next_check?.id,
              available: session.next_check?.available,
              revision: session.revision,
              state: session.state,
              runState: run.state,
              runError: run.error,
              message: root?.querySelector('.message.error')?.textContent,
              debrief: Boolean(root?.querySelector('#debrief-title')),
              canAdvance: Boolean(advance && advance.getBoundingClientRect().width > 0 &&
                advance.getBoundingClientRect().height > 0),
            };
          });
        } catch (error) {
          // A coach navigation can abort this fetch before the context is torn down.
          if (/Execution context was destroyed|navigation|Failed to fetch|session returned (502|503|504)/.test(error.message)) {
            await page.waitForTimeout(500);
            continue;
          }
          throw error;
        }
        // The demonstration opens the broken file at main before it repairs it.
        if (!gitCommit && /\/gitea\/remotelab\/django-app\/src\/branch\/main\//.test(state.url)) gitSourceSeen = true;
        const commitView = state.url.match(/\/gitea\/remotelab\/django-app\/commit\/([0-9a-f]{40})(?:[?#]|$)/);
        if (commitView) gitCommit = commitView[1];
        if (observations.at(-1)?.check !== state.check || state.message || state.debrief) {
          observations.push({check: state.check, available: state.available,
            state: state.state, message: state.message, url: state.url});
        }
        if (state.debrief) {
          let runState;
          try {
            runState = await page.evaluate(async () => {
              const handoff = JSON.parse(sessionStorage.getItem('argo-coach:handoff'));
              const response = await fetch(`/coach/learning/api/runs/${handoff.run}`);
              if (!response.ok) throw new Error(`run returned ${response.status}`);
              return (await response.json()).state;
            });
          } catch (error) {
            if (/Execution context was destroyed|navigation|Failed to fetch|run returned (502|503|504)/.test(error.message)) {
              await page.waitForTimeout(500);
              continue;
            }
            throw error;
          }
          outcome = runState === 'COMPLETED' ? 'completed' : `debrief with run ${runState}`;
          // A Git repair ends by reviewing, in Gitea, the commit Argo deployed.
          const gitRepair = ['git', 'argo-and-git', 'terminal'].includes(surface);
          if (gitRepair && outcome === 'completed' && (!gitCommit || gitCommit !== state.revision ||
              (scenario === 'missing-configmap' && !gitSourceSeen))) {
            outcome = `Git demonstration incomplete: source=${gitSourceSeen}, commit=${gitCommit}, deployed=${state.revision}`;
          }
          break;
        }
        if (state.message) { outcome = 'demo error'; break; }
        if (state.runState === 'FAILED' || state.runState === 'ABORTED') {
          outcome = `${state.runState}: ${state.runError || 'no detail'}`;
          break;
        }
        if (state.state === 'FAILED' || state.state === 'ABORTED') {
          outcome = state.state;
          break;
        }
        if (state.canAdvance && !autoplay) {
          await page.locator('#argocd-coach-host [data-action="advance"]').click({timeout: 1000, noWaitAfter: true})
            .catch(() => {});
        }
        await page.waitForTimeout(1000);
      }
    } catch (error) {
      outcome = `runner error: ${error.message.slice(0, 250)}`;
    }
    page.off('dialog', acceptDialog);
    if (outcome === 'completed' && dialogs.length) {
      outcome = `unexpected browser dialog: ${dialogs.map(dialog => dialog.type).join(', ')}`;
    }
    results.push({scenario, level, environment, outcome, dialogs,
      checks: [...new Set(observations.map(item => item.check).filter(Boolean))],
      last: observations.at(-1)});
    await page.evaluate(results => sessionStorage.setItem('argo-coach:demo-matrix-results', JSON.stringify(results)), results)
      .catch(() => {});
  }
  if (results.some(result => result.outcome !== 'completed')) {
    throw new Error(`Demo matrix failed: ${JSON.stringify(results)}`);
  }
  return results;
}

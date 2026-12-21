<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta http-equiv="X-UA-Compatible" content="IE=Edge">
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="-1">
<link rel="shortcut icon" href="/images/favicon.png">
<title>软件中心 - Airbox</title>
<link rel="stylesheet" type="text/css" href="/index_style.css">
<link rel="stylesheet" type="text/css" href="/form_style.css">
<link rel="stylesheet" type="text/css" href="/res/softcenter.css">
<link rel="stylesheet" type="text/css" href="/res/airbox.css">
<script type="text/javascript" src="/js/jquery.js"></script>
<script type="text/javascript" src="/state.js"></script>
<script type="text/javascript" src="/general.js"></script>
<script type="text/javascript" src="/popup.js"></script>
<script type="text/javascript" src="/res/softcenter.js"></script>
<script type="text/javascript" src="/res/airbox.js"></script>
<script type="text/javascript">
function menu_hook() {
    tabtitle[tabtitle.length - 1] = new Array('', 'Airbox');
    tablink[tablink.length - 1] = new Array('', 'Module_airbox.asp');
}
function init() {
    // First, so that an error in the firmware's scripts does not stop the page.
    Airbox.init();
    show_menu(menu_hook);
}
</script>
</head>
<body id="app" skin='<% nvram_get("sc_skin"); %>' onload="init();">
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="ab-logo" viewBox="46 46 348 348"><path fill="#63B9CD" d="M258.9 46 376 139.7 181.1 196 64 102.3Z"/><path fill="#3F8FA3" d="M64 102.3 181.1 196 181.1 224 64 130.3Z"/><path fill="#4FA5BA" d="M181.1 196 376 139.7 376 167.7 181.1 224Z"/><path fill="#B3C2C8" d="M64 154.3 181.1 248 181.1 370 64 276.3Z"/><path fill="#DFE8EB" d="M181.1 248 376 191.7 376 313.7 181.1 370Z"/><path fill="#3F8FA3" d="M64 276.3 181.1 370 181.1 394 64 300.3Z"/><path fill="#4FA5BA" d="M181.1 370 376 313.7 376 337.7 181.1 394Z"/></symbol>
  <symbol id="ab-i-up" viewBox="0 0 24 24"><path d="M12 15.5V4M7 8.5 12 4l5 4.5M4.500 15v4.500h15V15"/></symbol>
  <symbol id="ab-i-pen" viewBox="0 0 24 24"><path d="m4 20 1-4.200L16 4.800l3.200 3.200L8.200 19zM13.800 7l3.200 3.200"/></symbol>
  <symbol id="ab-i-down" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></symbol>
  <symbol id="ab-i-ok" viewBox="0 0 24 24"><path d="m5 12.500 4.800 4.800L19.500 7.200"/></symbol>
  <symbol id="ab-i-more" viewBox="0 0 24 24"><path stroke-width="3" d="M5 12h.01M12 12h.01M19 12h.01"/></symbol>
  <symbol id="ab-i-full" viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></symbol>
  <symbol id="ab-i-small" viewBox="0 0 24 24"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></symbol>
  <symbol id="ab-i-warn" viewBox="0 0 24 24"><path d="M12 3.500 21.500 20h-19zM12 10v4.500M12 17.300h.01"/></symbol>
</svg>
<div id="TopBanner"></div>
<div id="Loading" class="popup_bg"></div>
<table class="content" align="center" cellpadding="0" cellspacing="0"><tr>
<td width="17">&nbsp;</td>
<td valign="top" width="202"><div id="mainMenu"></div><div id="subMenu"></div></td>
<td valign="top"><div id="tabMenu" class="submenuBlock"></div>
<main class="ab" id="ab">
  <header class="ab-top" id="ab-top">
    <span class="ab-logo"><svg aria-hidden="true"><use href="#ab-logo"/></svg></span>
    <div>
      <h1>Airbox</h1>
      <p class="ab-state" role="status"><i class="ab-dot"></i><b id="ab-st"></b><span id="ab-stx"></span></p>
    </div>
    <div class="ab-acts"><button class="ab-btn bare" id="ab-restart">重启</button>
      <button class="ab-switch" id="ab-power" role="switch" aria-checked="false" aria-label="启用 Airbox"></button>
      <a class="ab-back" id="ab-back" href="/Module_Softcenter.asp" title="返回软件中心" aria-label="返回软件中心"></a></div>
  </header>
  <div class="ab-notice" id="ab-notice" hidden></div>

  <section aria-labelledby="ab-h-cfg">
    <div class="ab-head"><h2 id="ab-h-cfg">配置</h2>
      <div class="ab-acts" id="ab-cfg-acts">
        <button class="ab-btn" id="ab-new">从示例新建</button>
        <button class="ab-btn main" id="ab-up"><svg class="i" aria-hidden="true"><use href="#ab-i-up"/></svg>上传配置</button>
      </div>
      <input type="file" id="ab-file" accept=".json,.jsonc,application/json" multiple hidden></div>
    <ul class="ab-list" id="ab-list" hidden></ul>
    <div class="ab-empty" id="ab-empty" hidden><b>还没有配置</b><p>上传一份 sing-box 配置，或者从示例改起。</p>
      <div class="ab-acts"><button class="ab-btn" id="ab-new2">从示例新建</button><button class="ab-btn main" id="ab-up2"><svg class="i" aria-hidden="true"><use href="#ab-i-up"/></svg>上传配置</button></div></div>
    <p class="ab-tip" id="ab-tip" role="status" hidden>也可以把文件拖到上面的列表里。</p>
  </section>

  <section aria-labelledby="ab-h-log">
    <div class="ab-head"><h2 id="ab-h-log">日志</h2>
      <div class="ab-acts"><label class="ab-check"><input type="checkbox" id="ab-follow" checked>跟随最新</label>
        <button class="ab-btn bare" id="ab-log-clear">清空</button><button class="ab-btn bare" id="ab-log-save">下载</button></div></div>
    <div class="ab-log" id="ab-log" tabindex="0" role="log" aria-label="运行日志"></div>
  </section>

  <section class="ab-core" aria-labelledby="ab-h-core">
    <div><h2 id="ab-h-core">核心</h2><p id="ab-core-now"></p></div>
    <label class="ab-field">版本<select id="ab-edition"><option value="lite">lite</option><option value="full">full</option></select></label>
    <label class="ab-field">更新通道<select id="ab-channel"><option value="release">Release</option><option value="rc">rc</option><option value="beta">beta</option><option value="alpha">alpha</option></select></label>
    <button class="ab-btn" id="ab-core-check">检查更新</button>
    <p class="wide" id="ab-core-hint"></p>
    <div class="ab-offer" id="ab-offer" role="status" hidden></div>
  </section>
</main>
</td>
<td width="10" align="center" valign="top">&nbsp;</td>
</tr></table>
<div id="footer"></div>
</body>
</html>

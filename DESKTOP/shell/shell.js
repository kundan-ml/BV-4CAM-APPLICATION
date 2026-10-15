window.showStartupError=(message)=>{
  document.body.classList.add('error');
  document.getElementById('title').textContent='The workstation could not start';
  document.getElementById('message').textContent=message;
  document.getElementById('details').textContent='Check the HALCON installation, machine configuration and the desktop / launcher logs in your data folder. Close this window before trying again.';
};
if(window.__startupError)window.showStartupError(window.__startupError);

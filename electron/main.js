const { app, BrowserWindow } = require("electron");
const { spawn } = require("child_process");
const path = require("path");
const http = require("http");

let backendProcess = null;

function startBackend() {
    const backendPath = path.join(__dirname, "..", "backend");

    backendProcess = spawn(
        "python",
        [
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000"
        ],
        {
            cwd: backendPath,
            shell: true
        }
    );

    backendProcess.stdout.on("data", (data) => {
        console.log(data.toString());
    });

    backendProcess.stderr.on("data", (data) => {
        console.log(data.toString());
    });

    backendProcess.on("close", (code) => {
        console.log("Backend exited:", code);
    });
}

function waitForBackend(callback) {

    const timer = setInterval(() => {

        http.get("http://127.0.0.1:8000/", (res) => {

            if (res.statusCode === 200) {

                clearInterval(timer);

                callback();

            }

        }).on("error", () => {});

    },1000);

}

function createWindow(){

    const win = new BrowserWindow({

        width:1200,

        height:800

    });

    win.loadFile(path.join(__dirname,"..","frontend","index.html"));

}

app.whenReady().then(()=>{

    startBackend();

    waitForBackend(()=>{

        createWindow();

    });

});

app.on("window-all-closed",()=>{

    if(backendProcess){

        backendProcess.kill();

    }

    app.quit();

});
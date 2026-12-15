"""Start a disposable shared hub and open the browser on an available local port."""
import webbrowser
from server import Hub,serve
if __name__=='__main__':
    hub=Hub()
    httpd=serve(hub,0)
    url=f'http://127.0.0.1:{httpd.server_port}/m/ST/'
    print('NewWave Integration Hub | SIMULATION ONLY |',url,flush=True)
    try:
        webbrowser.open(url)
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        hub.close()

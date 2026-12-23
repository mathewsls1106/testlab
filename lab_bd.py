"""Plugin de pytest: cada proceso usa su propio clon de la BD ya migrada, sin volver a migrar."""
import fcntl
import itertools
import os

PLANTILLA = os.environ.get('LAB_BD_PLANTILLA')
_candado = None


def _clon_libre():
    """Toma el primer clon que ningún otro proceso use; el candado se libera al morir el proceso."""
    global _candado
    import psycopg
    for numero in itertools.count():
        archivo = open(f'/tmp/lab-clon-{numero}', 'a+')
        try:
            fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            archivo.close()
            continue
        _candado = archivo
        nombre = f'{PLANTILLA}_{os.environ["LAB_CORRIDA"]}_{numero}'
        with psycopg.connect(host='postgres', user='postgres', password='postgres', dbname='postgres',
                             autocommit=True) as conexion:
            if not conexion.execute('SELECT 1 FROM pg_database WHERE datname = %s', [nombre]).fetchone():
                conexion.execute(f'CREATE DATABASE {nombre} TEMPLATE {PLANTILLA}')
        return nombre


def _usar_clon(*args, **kwargs):
    from django.db import connections
    conexion = connections['default']
    conexion.close()
    nombre = _clon_libre()
    conexion.settings_dict['NAME'] = nombre
    conexion.settings_dict['TEST']['NAME'] = nombre
    return []


def pytest_configure(config):
    if PLANTILLA:
        import django.test.utils
        django.test.utils.setup_databases = _usar_clon
        django.test.utils.teardown_databases = lambda *args, **kwargs: None

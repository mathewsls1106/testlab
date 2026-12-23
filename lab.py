"""Se ejecuta dentro del contenedor: copia el código a /work y corre la herramienta pedida."""
import argparse
import ast
import collections
import concurrent.futures
import fcntl
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SRC, REPORTES = Path('/src'), Path('/reportes')
# Mutación usa el volumen, una carpeta por módulo (para `testlab ver`); lo demás, disco propio del contenedor.
# Así todo corre en paralelo.
ETIQUETA = '-'.join(Path(arg).stem for arg in itertools.takewhile(lambda arg: arg != '--', sys.argv[2:])
                    if arg.endswith('.py'))
WORK = Path(f'/work/{ETIQUETA}/app' if sys.argv[1] == 'mut' else '/tmp/lab/app')
OMITIR = {'.git', '.claude', '.venv', 'venv', 'node_modules', '__pycache__', 'dumps', 'mutants',
          '.ruff_cache', '.mypy_cache', '.pytest_cache', 'Documentacion'}
SIN_RUIDO = ['-p', 'no:randomly', '-p', 'no:sugar']


def sincronizar():
    WORK.mkdir(parents=True, exist_ok=True)
    for viejo in WORK.iterdir():
        if viejo.name == 'mutants':
            continue
        shutil.rmtree(viejo) if viejo.is_dir() and not viejo.is_symlink() else viejo.unlink()
    shutil.copytree(SRC, WORK, dirs_exist_ok=True, symlinks=True,
                    ignore=lambda _, nombres: OMITIR.intersection(nombres))


def conectar():
    import psycopg
    return psycopg.connect(host='postgres', user='postgres', password='postgres', dbname='postgres', autocommit=True)


def preparar_bd():
    """Migra una BD plantilla y la reutiliza mientras no cambien las migraciones ni los settings."""
    if not (WORK / 'manage.py').exists():
        return []
    huella = hashlib.sha1()
    for ruta in sorted([*WORK.glob('**/migrations/**/*'), *WORK.glob('**/permisos_autorizacion.py'),
                        *WORK.glob('config/settings/*.py')]):
        # mutants/ es de la corrida anterior de `mut`: contarlo obligaría a migrar otra vez.
        if ruta.is_file() and 'mutants' not in ruta.relative_to(WORK).parts:
            huella.update(str(ruta.relative_to(WORK)).encode() + ruta.read_bytes())
    plantilla = f'lab_{huella.hexdigest()[:12]}'
    entorno = {'CELERY_BROKER_URL': 'memory://', 'LAB_BD_PLANTILLA': plantilla,
               'LAB_CORRIDA': os.urandom(3).hex(), 'PYTHONPATH': '/lab'}
    os.environ.update(entorno)

    def usar(nombre):
        os.environ['POSTGRES_DB'] = nombre
        os.environ['DATABASE_URL'] = f'postgres://postgres:postgres@postgres:5432/{nombre}'

    with conectar() as conexion:
        conexion.execute('SELECT pg_advisory_lock(1)')  # dos corridas a la vez migran una sola vez
        if not conexion.execute('SELECT 1 FROM pg_database WHERE datname = %s', [plantilla]).fetchone():
            print('Migrando la BD plantilla (solo cuando cambian las migraciones)...', flush=True)
            conexion.execute(f'DROP DATABASE IF EXISTS {plantilla}_tmp')
            conexion.execute(f'CREATE DATABASE {plantilla}_tmp')
            usar(f'{plantilla}_tmp')
            ini = (WORK / 'pytest.ini').read_text() if (WORK / 'pytest.ini').exists() else ''
            ajustes = re.search(r'DJANGO_SETTINGS_MODULE\s*=\s*(\S+)', ini)
            opcion = [f'--settings={ajustes.group(1)}'] if ajustes else []
            migracion = subprocess.run([sys.executable, 'manage.py', 'migrate', '--noinput', *opcion],
                                       cwd=WORK, capture_output=True, text=True)
            if migracion.returncode:
                sys.exit(migracion.stdout[-1500:] + migracion.stderr[-3000:])
            conexion.execute(f'ALTER DATABASE {plantilla}_tmp RENAME TO {plantilla}')
    usar(plantilla)
    return ['-p', 'lab_bd']


def borrar_clones():
    if 'LAB_CORRIDA' not in os.environ:
        return
    with conectar() as conexion:
        for (nombre,) in conexion.execute('SELECT datname FROM pg_database WHERE datname LIKE %s',
                                          [f'%\\_{os.environ["LAB_CORRIDA"]}\\_%']).fetchall():
            conexion.execute(f'DROP DATABASE {nombre} WITH (FORCE)')


def correr(*comando):
    return subprocess.run([str(parte) for parte in comando], cwd=WORK).returncode


def separar(args):
    if '--' not in args:
        sys.exit('Falta "--" entre los archivos y las pruebas. Ej: testlab mut a.py -- tests/test_a.py')
    corte = args.index('--')
    archivos, pruebas = args[:corte], args[corte + 1:]
    faltan = [ruta for ruta in archivos + pruebas
              if not ruta.startswith('-') and not (WORK / ruta.split('::')[0]).exists()]
    if not archivos or not pruebas or faltan:
        sys.exit(f'Archivos o pruebas inválidos: {faltan or "lista vacía"}')
    return archivos, pruebas


def cobertura(args, bd):
    archivos, pruebas = separar(args)
    config = WORK / '.lab-coveragerc'
    config.write_text('[run]\nbranch = True\ninclude =\n'
                      + ''.join(f'    {ruta}\n' for ruta in archivos)
                      + '[html]\nshow_contexts = True\n')
    return correr(sys.executable, '-m', 'pytest', *SIN_RUIDO, *bd, '-q', '--cov', f'--cov-config={config}', '--cov-branch', '--cov-context=test',
                  '--cov-report=term-missing', f'--cov-report=html:{REPORTES}/cobertura', *pruebas)


def mutacion(args, bd):
    corte = args.index('--') if '--' in args else len(args)
    parser = argparse.ArgumentParser(prog='testlab mut')
    parser.add_argument('-f', '--funcion', action='append', default=[], help='patrón, ej: *calcular_total*')
    parser.add_argument('-j', type=int, default=10, help='mutantes en paralelo')
    opciones, archivos = parser.parse_known_args(args[:corte])
    archivos, pruebas = separar(archivos + args[corte:])

    # Verde primero (y con la BD ya migrada): si la suite falla, todo mutante parecería detectado.
    if correr(sys.executable, '-m', 'pytest', *SIN_RUIDO, *bd, '-q', *pruebas):
        sys.exit('La suite no pasa sin mutar: corrige eso antes de medir mutaciones.')

    shutil.rmtree(WORK / 'mutants', ignore_errors=True)
    raices = sorted({ruta.split('/')[0] for ruta in archivos})
    otros = sorted(ruta.name for ruta in WORK.iterdir() if ruta.name not in raices and ruta.name != 'mutants')
    config = {
        'source_paths': raices,
        'only_mutate': archivos,
        'also_copy': otros,
        'pytest_add_cli_args': SIN_RUIDO + bd,
        'pytest_add_cli_args_test_selection': pruebas,
        'process_isolation': 'forkserver',
        # Mayúsculas/minúsculas repite lo que ya prueba string.wrap; los logs no son comportamiento.
        'disable_mutation_types': ['string.lower', 'string.upper'],
        'do_not_mutate_patterns': [r'logger\.\w+'],
        'use_git_change_detection': False,
    }
    pyproject = WORK / 'pyproject.toml'
    previo = pyproject.read_text() if pyproject.exists() else ''
    pyproject.write_text(previo + '\n[tool.mutmut]\n'
                         + ''.join(f'{clave} = {json.dumps(valor)}\n' for clave, valor in config.items()))
    codigo = correr('mutmut', 'run', '--max-children', opciones.j, *opciones.funcion)
    resumen(archivos)
    return codigo


def no_mutables(archivos):
    """Funciones que mutmut omite por sus decoradores (ej. @action, @property): sin este aviso un 100 % engaña."""
    omitidas = []
    for archivo in archivos:
        for nodo in ast.walk(ast.parse((WORK / archivo).read_text())):
            if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) or not nodo.decorator_list:
                continue
            decoradores = [ast.unparse(decorador) for decorador in nodo.decorator_list]
            if len(decoradores) > 1 or decoradores[0] not in ('staticmethod', 'classmethod'):
                omitidas.append(f'{archivo}:{nodo.lineno} {nodo.name} (@{", @".join(decoradores)})')
    return omitidas


def nombre_funcion(mutante):
    """modulo.xǁClaseǁmetodo__mutmut_1 -> Clase.metodo; modulo.x_funcion__mutmut_1 -> funcion."""
    nombre = mutante.rsplit('__mutmut_', 1)[0].split('.')[-1]
    if nombre.startswith('xǁ'):
        return nombre.removeprefix('xǁ').replace('ǁ', '.')
    return nombre.removeprefix('x_')


def resumen(archivos):
    salida = subprocess.run(['mutmut', 'results', '--all', 'true'], cwd=WORK, capture_output=True, text=True).stdout
    estados = dict(re.findall(r'^\s*(\S+__mutmut_\d+): (.+)$', salida, re.M))
    estados = {mutante: estado for mutante, estado in estados.items() if estado != 'not checked'}
    if not estados:
        print(salida[-3000:])
        sys.exit('mutmut no evaluó ningún mutante.')
    por_funcion = collections.defaultdict(collections.Counter)
    for mutante, estado in estados.items():
        por_funcion[nombre_funcion(mutante)][estado] += 1
    total = collections.Counter(estados.values())
    lineas = ['# Mutation testing', '',
              f'Detectados {total["killed"]} de {len(estados)} ({total["killed"] / len(estados):.0%}). '
              + ', '.join(f'{estado}: {n}' for estado, n in total.most_common()), '',
              '| Función | Detectados | Total | Otros |', '|---|---|---|---|']
    for funcion, cuenta in sorted(por_funcion.items(), key=lambda par: par[1]['killed'] / sum(par[1].values())):
        otros = ', '.join(f'{estado}: {n}' for estado, n in cuenta.items() if estado != 'killed')
        lineas.append(f'| {funcion} | {cuenta["killed"]} | {sum(cuenta.values())} | {otros} |')
    omitidas = no_mutables(archivos)
    if omitidas:
        lineas += ['', 'Sin evaluar por sus decoradores (mutar a mano si importan):', '',
                   *(f'- {funcion}' for funcion in omitidas)]
    print('\n'.join(lineas))
    lineas += ['', '## Mutantes no detectados', '']
    vivos = [mutante for mutante, estado in estados.items() if estado != 'killed']
    with concurrent.futures.ThreadPoolExecutor(8) as hilos:
        diffs = hilos.map(lambda mutante: subprocess.run(['mutmut', 'show', mutante], cwd=WORK, capture_output=True,
                                                         text=True).stdout, vivos)
    for mutante, diff in zip(vivos, diffs):
        lineas += [f'### {mutante} ({estados[mutante]})', '```diff', diff.strip(), '```', '']
    (REPORTES / f'mutacion-{ETIQUETA}.md').write_text('\n'.join(lineas))


def main():
    comando, args = sys.argv[1], sys.argv[2:]
    if comando == 'ver':
        for carpeta in sorted(Path('/work').glob('*/app')):
            salida = subprocess.run(['mutmut', 'show', *args], cwd=carpeta, capture_output=True, text=True)
            if salida.returncode == 0 and salida.stdout.strip():
                print(salida.stdout)
                return 0
        sys.exit('Ese mutante no está en las últimas corridas de `testlab mut`.')
    if comando == 'mut':
        WORK.mkdir(parents=True, exist_ok=True)
        candado = open(WORK.parent / 'candado', 'w')
        fcntl.flock(candado, fcntl.LOCK_EX)
    sincronizar()
    bd = preparar_bd()
    if comando == 'shell':
        return correr('bash')
    if comando == 'test':
        return correr(sys.executable, '-m', 'pytest', '-p', 'no:randomly', *bd, *args)
    if comando == 'orden':
        return max(correr(sys.executable, '-m', 'pytest', '-p', 'no:sugar', *bd, '-q', *args)
                   for _ in range(3))
    return {'cov': cobertura, 'mut': mutacion}[comando](args, bd)


if __name__ == '__main__':
    try:
        codigo = main()
    finally:
        borrar_clones()
        for ruta in [REPORTES, *REPORTES.rglob('*')]:
            os.chown(ruta, int(os.environ['LAB_UID']), int(os.environ['LAB_GID']))
    sys.exit(codigo)

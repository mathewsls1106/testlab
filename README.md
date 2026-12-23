# testlab

Banco de pruebas temporal para proyectos Python y Django. Corre pruebas, cobertura y mutation testing en contenedores desechables, sin modificar el repositorio probado ni agregarle dependencias.

## Instalación

Requiere Docker con Compose y Git.

```bash
git clone https://github.com/mathewsls1106/testlab.git
ln -s "$PWD/testlab/testlab" ~/.local/bin/testlab
```

## Uso

Desde el repositorio o worktree que se quiere probar:

| Comando | Qué hace |
|---|---|
| `testlab test [args de pytest]` | Corre las pruebas |
| `testlab cov <archivo.py>... -- <pruebas>...` | Cobertura de líneas y ramas de esos archivos |
| `testlab mut [-f patrón] [-j N] <archivo.py>... -- <pruebas>...` | Mutation testing de esos archivos |
| `testlab orden <pruebas>...` | 3 corridas en orden aleatorio |
| `testlab ver <mutante>` | Diff de un mutante de la última corrida |
| `testlab shell` | Consola dentro del banco |
| `testlab down` | Borra contenedores, base de datos y volumen |

## Cómo funciona

- Monta el código en solo lectura y trabaja sobre una copia.
- Usa un Postgres propio en memoria, en una red sin salida a internet.
- En Django, migra una base plantilla una vez y la clona en cada corrida.
- Si el proyecto tiene `compose/django/Dockerfile` con una etapa `dev`, parte de esa imagen; si no, usa `Dockerfile.generico`.
- Si existe `.envs/.local/.django`, carga esas variables en el contenedor.

## Límites

- mutmut no evalúa funciones con decoradores distintos de `@staticmethod` y `@classmethod`. `testlab mut` lista las que omitió.
- Los reportes quedan en `reportes/` e incluyen código del proyecto probado. Git los ignora: no los publiques.

## Licencia

Copyright 2026 UNI2 Microcrédito S.A.S. Todos los derechos no otorgados expresamente quedan reservados.

Distribuido bajo la [PolyForm Noncommercial License 1.0.0](LICENSE.md): se puede usar, modificar y compartir solo con fines no comerciales y conservando el aviso de copyright. El uso comercial requiere autorización escrita de UNI2 Microcrédito S.A.S.

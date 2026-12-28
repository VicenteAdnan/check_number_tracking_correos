# Ruta Postal

Panel interno de seguimiento de Correos de México. Flask sirve el panel y recibe las guías. Un proceso independiente consulta el [formulario público](https://www.correosdemexico.gob.mx/SSLServicios/SeguimientoEnvio/Seguimiento.aspx) mediante una sesión ASP.NET por guía. No depende de una API privada. El HTML puede cambiar.

## Arranque local

Crea un archivo local `.env` con dos contraseñas diferentes y largas en las variables `POSTGRES_PASSWORD` y `APP_PASSWORD`, una por línea en formato CLAVE=valor. Con Docker activo ejecuta:

    docker compose up -d --build

Abre http://localhost:8000 con usuario **admin** y APP_PASSWORD. Espera a que el worker inicialice las tablas. El volumen data conserva PostgreSQL. Usa TLS y acceso restringido si instalas un proxy.

## Uso

Descarga la plantilla desde el panel. En la primera hoja pon **Guía** como texto (6 a 13 caracteres alfanuméricos) y **Año** opcional. Se usa el año actual de Ciudad de México por defecto y se aceptan los dos anteriores. Máximo 1000 filas, 3 MB y columnas dentro de las primeras 50. Evita fórmulas. Un error de validación rechaza todo el lote. Las columnas **Destinatario** y **Descripción** son opcionales y se pueden buscar en el panel. Al repetir guía y año, el último valor no vacío de cada campo actualiza el registro sin borrar el historial. Solo se envían la guía y el año a Correos.

El proceso consulta en serie con cuatro segundos de pausa. Actualiza cada seis horas y reintenta errores y consultas sin resultados cada hora. Conserva los últimos movimientos disponibles y guarda en snapshots cada cambio del historial. El panel consulta la base cada 15 segundos. La última consulta incluye intentos fallidos.

**Recogido** requiere una mención explícita de recogida o entrega en ventanilla. **Entregado** no confirma recogida. Ambos detienen el sondeo automático y admiten actualización individual. Los avisos requieren consultar el detalle. La clasificación es heurística. Antes de usarla para decisiones operativas, contrasta eventos reales con el portal. El lector espera fecha, hora opcional, ubicación y evento en tabla. La prueba en vivo inicial solo cubre una guía sin resultados.

## GitHub Actions y Argo CD

1. Habilita Actions, escritura del token en Packages y Contents y permite al workflow actualizar main. Si la rama exige PR, adapta la actualización del tag a ese flujo. El workflow prueba con PostgreSQL temporal, construye la imagen Linux amd64 y publica en GHCR con el SHA. Un commit actualiza k8s/kustomization.yaml. Espera a que el tag deje de ser pending.
2. Con el contexto de Kubernetes correcto, Argo CD instalado en argocd y una StorageClass predeterminada, crea el namespace y los secretos. Usa un archivo .env dedicado al clúster con solo las dos claves indicadas.

       kubectl create namespace ruta-postal
       kubectl -n ruta-postal create secret generic tracking --from-env-file=.env

3. Para la imagen privada crea en ruta-postal un Secret docker-registry llamado ghcr para ghcr.io con permiso read:packages. Para una imagen pública puedes quitar imagePullSecrets. Si GitHub es privado registra el repositorio en Argo CD con acceso de lectura.
4. Aplica la aplicación y abre un túnel local una vez sincronizada.

       kubectl apply -f argocd/application.yaml
       kubectl -n ruta-postal port-forward svc/tracking 8000:80

El servicio es interno. Permite salida HTTPS hacia Correos y DNS. PostgreSQL usa un PVC de 5 Gi y una instancia. Configura copias de seguridad antes de producción. Cambiar el Secret no rota la contraseña en un volumen existente.

## Pruebas

Con Python 3.14 instala requirements.txt y ejecuta `python -m unittest -v`. Para incluir integración usa exclusivamente una base vacía desechable llamada tracking, usuario tracking, y define PGHOST, POSTGRES_PASSWORD y TEST_DB=1. La integración simula Correos y escribe datos de prueba.

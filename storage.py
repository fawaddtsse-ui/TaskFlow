from pathlib import Path

import boto3
from flask import current_app


class AttachmentStorage:
    def _backend(self):
        return current_app.config["TASKFLOW_STORAGE_BACKEND"]

    def _s3_client(self):
        return boto3.client(
            "s3",
            endpoint_url=current_app.config.get("S3_ENDPOINT_URL") or None,
            region_name=current_app.config.get("S3_REGION") or None,
        )

    def save(self, storage_key, stream, content_type):
        if self._backend() == "s3":
            self._s3_client().put_object(
                Bucket=current_app.config["S3_BUCKET"],
                Key=storage_key,
                Body=stream,
                ContentType=content_type,
            )
            return
        folder = Path(current_app.config["UPLOAD_FOLDER"])
        folder.mkdir(parents=True, exist_ok=True)
        target = (folder / storage_key).resolve()
        if target.parent != folder.resolve():
            raise ValueError("Invalid attachment storage key.")
        stream.seek(0)
        with target.open("wb") as attachment_file:
            while chunk := stream.read(64 * 1024):
                attachment_file.write(chunk)

    def read(self, storage_key):
        if self._backend() == "s3":
            response = self._s3_client().get_object(
                Bucket=current_app.config["S3_BUCKET"], Key=storage_key
            )
            return response["Body"].read()
        folder = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
        target = (folder / storage_key).resolve()
        if target.parent != folder:
            raise ValueError("Invalid attachment storage key.")
        return target.read_bytes()

    def delete(self, storage_key):
        if self._backend() == "s3":
            self._s3_client().delete_object(
                Bucket=current_app.config["S3_BUCKET"], Key=storage_key
            )
            return
        folder = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
        target = (folder / storage_key).resolve()
        if target.parent != folder:
            raise ValueError("Invalid attachment storage key.")
        try:
            target.unlink()
        except FileNotFoundError:
            return


attachment_storage = AttachmentStorage()

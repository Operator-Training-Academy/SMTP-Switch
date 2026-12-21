"""Submit two messages through the local demo's normal authenticated SMTP listener."""

import getpass
import smtplib
from email.message import EmailMessage


def send_pair(username: str, password: str, port: int = 2525) -> None:
    with smtplib.SMTP("127.0.0.1", port, timeout=10) as smtp:
        smtp.login(username, password)
        for i in (1, 2):
            message = EmailMessage()
            message["From"] = "demo@example.test"
            message["To"] = "sink@example.test"
            message["Subject"] = f"Local quota test {i}"
            message.set_content("Submitted by the SMTP-Switch local demo.")
            smtp.send_message(message)
            print(f"Queued: {message['Subject']}")


if __name__ == "__main__":
    send_pair(input("Sending account: "), getpass.getpass("Sending password: "))

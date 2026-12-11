from locust import HttpUser, task, between

class NguoiDoc(HttpUser):
    wait_time = between(0.5, 1)

    @task(3)
    def trang_chu(self):
        self.client.get("/")

    @task(1)
    def health(self):
        self.client.get("/health")
from locust import FastHttpUser, task, between


class NguoiDoc(FastHttpUser):
    wait_time = between(0.5, 1)
    # Chung chi tu ky (Learner Lab khong co domain) nen khong kiem tra chung chi
    insecure = True

    @task(3)
    def trang_chu(self):
        self.client.get("/")

    @task(1)
    def health(self):
        self.client.get("/health")
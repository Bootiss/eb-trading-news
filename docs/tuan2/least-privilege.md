# Least-privilege review cho LabRole và LabInstanceProfile (tuần 2)

Ngày kiểm tra: 19/12/2026. Account 047869027680, region us-east-1, environment eb-news-env.

## 1. Hiện trạng

Lệnh đã chạy:

```
aws iam list-attached-role-policies --role-name LabRole
aws iam list-role-policies --role-name LabRole
aws iam get-instance-profile --instance-profile-name LabInstanceProfile
aws elasticbeanstalk describe-configuration-settings --application-name eb-trading-news --environment-name eb-news-env
```

Kết quả:

- eb-news-env dùng LabRole làm ServiceRole và LabInstanceProfile làm IamInstanceProfile cho EC2.
- LabInstanceProfile chứa đúng một role là LabRole. Như vậy dịch vụ Elastic Beanstalk và máy EC2 chạy app đang dùng chung một role.
- LabRole có 7 managed policy, không có inline policy:
  - VocLabPolicy1, VocLabPolicy2, VocLabPolicy3 (policy của AWS Academy tạo cho lab)
  - AmazonSSMManagedInstanceCore
  - AmazonEKSClusterPolicy
  - AmazonEKSWorkerNodePolicy
  - AmazonEC2ContainerRegistryReadOnly

## 2. Nhận xét

- Dùng chung một role cho service và EC2 là thừa quyền. Nếu app trên EC2 bị chiếm quyền thì kẻ tấn công có luôn quyền quản lý environment của Beanstalk.
- 3 policy EKS và ECR không liên quan tới app này. App không chạy container, không dùng Kubernetes.
- 3 policy VocLabPolicy do AWS Academy gắn để sinh viên làm được nhiều bài lab khác nhau, phạm vi rộng hơn nhiều so với nhu cầu của một app Flask.
- AmazonSSMManagedInstanceCore chỉ cần khi muốn vào máy bằng Session Manager. App không cần quyền này để chạy.
- RDS không cấp quyền qua IAM. Kết nối 3306 được giới hạn bằng security group: RDS sg-06aaf65002f04eff4 chỉ nhận từ security group EC2 sg-003a79d3301a400b6.

## 3. Quyền app thật sự cần

EC2 (instance profile):

- Đọc mật khẩu DB trong Parameter Store /eb-news/db-password (ssm:GetParameter) và giải mã SecureString (kms:Decrypt qua SSM).
- Các quyền chuẩn của Beanstalk web tier: tải bản deploy từ bucket elasticbeanstalk-us-east-1-047869027680, đẩy log lên CloudWatch Logs. AWS gom sẵn trong managed policy AWSElasticBeanstalkWebTier.

Service role của Beanstalk:

- Theo dõi health và cập nhật platform. AWS gom sẵn trong AWSElasticBeanstalkEnhancedHealth và AWSElasticBeanstalkManagedUpdatesCustomerRolePolicy.

## 4. Đề xuất

Tách thành 2 role riêng:

- eb-news-ec2-role (gắn vào instance profile eb-news-ec2-profile): managed policy AWSElasticBeanstalkWebTier và inline policy bên dưới.
- eb-news-service-role: AWSElasticBeanstalkEnhancedHealth và AWSElasticBeanstalkManagedUpdatesCustomerRolePolicy.

Inline policy cho eb-news-ec2-role:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadDbPassword",
      "Effect": "Allow",
      "Action": "ssm:GetParameter",
      "Resource": "arn:aws:ssm:us-east-1:047869027680:parameter/eb-news/db-password"
    },
    {
      "Sid": "DecryptSecureString",
      "Effect": "Allow",
      "Action": "kms:Decrypt",
      "Resource": "*",
      "Condition": {
        "StringEquals": { "kms:ViaService": "ssm.us-east-1.amazonaws.com" }
      }
    }
  ]
}
```

## 5. Giới hạn trong Learner Lab

Learner Lab chặn iam:CreateRole. Tuần này lúc chạy eb create không truyền role thì bị lỗi NotAuthorizedError iam:CreateRole khi Beanstalk tự tạo aws-elasticbeanstalk-service-role. Vì vậy không tạo được 2 role ở mục 4, environment vẫn phải dùng LabRole và LabInstanceProfile. Đề xuất này để áp dụng khi chạy trên tài khoản AWS thật.

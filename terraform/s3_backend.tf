resource "random_id" "bucket_suffix" {
  byte_length = 4
}

# S3 Bucket for Terraform Remote State
resource "aws_s3_bucket" "terraform_state" {
  #checkov:skip=CKV_AWS_145:SSE-S3 AES256 is used instead of a dedicated KMS CMK ($1/mo) to avoid fixed KMS key charges for remote state.
  #checkov:skip=CKV_AWS_144:Cross-region replication is omitted to avoid duplicate cross-region S3 storage/transfer costs; versioning handles state recovery.
  #checkov:skip=CKV_AWS_18:S3 server access logging is omitted to avoid provisioning and paying for a secondary log destination bucket.
  #checkov:skip=CKV2_AWS_62:S3 event notifications are not required for Terraform remote state storage.
  bucket        = "orbitstack-tfstate-${random_id.bucket_suffix.hex}"
  force_destroy = true

  lifecycle {
    prevent_destroy = false
  }
}

resource "aws_s3_bucket_versioning" "terraform_state_versioning" {
  bucket = aws_s3_bucket.terraform_state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "terraform_state_crypto" {
  bucket = aws_s3_bucket.terraform_state.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "terraform_state_private" {
  bucket = aws_s3_bucket.terraform_state.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "terraform_state_lifecycle" {
  bucket = aws_s3_bucket.terraform_state.id

  rule {
    id     = "cleanup-old-state-versions"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }

    noncurrent_version_expiration {
      noncurrent_days = 90
    }
  }
}

# DynamoDB Table for Terraform State Locking
resource "aws_dynamodb_table" "terraform_locks" {
  #checkov:skip=CKV_AWS_119:Default AWS-owned encryption is used for the state lock table to avoid KMS CMK charges ($1/mo).
  name         = "orbitstack-tf-locks"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "LockID"

  point_in_time_recovery {
    enabled = true
  }

  attribute {
    name = "LockID"
    type = "S"
  }

  tags = {
    Name = "orbitstack-tf-locks"
  }
}
